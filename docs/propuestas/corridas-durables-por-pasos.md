# Propuesta: corridas durables por pasos (`omniflux_kit.runs`)

- Estado: **Aplazada** (2026-12-01). El dueño la considera sobreingeniería por ahora; se guarda para retomarla.
- No es un ADR: no está aceptada. Si se retoma, se convierte en ADR-008 (complementa ADR-002, ADR-004 y ADR-005 sin
  editarlos).
- Cuándo retomarla: cuando un flujo concreto necesite de verdad "enriquecer con varios sistemas, esperar a que un dato
  esté listo y reanudar desde un paso". Empezar por lo mínimo (reglas 1–3 y 13), no por todo el diseño.

## El problema

Es un caso que se repite en todos los proyectos y que se ha venido resolviendo mal:

1. El flujo arranca y conecta todo al inicio, lo vaya a usar o no.
2. Enriquece el dato con información de otros sistemas.
3. Al final entrega el resultado en uno o varios destinos.

Si un dato que enriquece aún no está listo, o un paso falla, hoy se reinicia desde cero. Se mantienen conexiones
abiertas de más (a la BD y a terceros) y la idempotencia no está clara.

Lo que se busca:
- Cada conexión se abre solo durante el paso que la usa y se cierra al terminar, como las dependencias de FastAPI.
- Un flujo puede esperar a que un dato esté listo y reanudarse desde un paso concreto sin repetir lo ya hecho.
- Todo es asíncrono, trazable, idempotente y con concurrencia acotada hacia la BD y los terceros.

## Evaluación de `pg_durable`

`pg_durable` (Microsoft, código abierto en 2026, licencia PostgreSQL) es el motor de las "durable functions" de Azure
HorizonDB. Ejecuta flujos durables dentro de PostgreSQL: pasos SQL, `df.http`, temporizadores, señales
(`wait_for_signal`/`signal`) y ramas paralelas, con el estado guardado en tablas. **La idea sirve; la extensión, hoy, no.**

| Punto | Lo que encontramos | Por qué choca |
|---|---|---|
| Madurez | El README dice "Preview"; su imagen Docker es "solo para evaluar, no para producción" | No es base para integraciones con el ERP |
| Instalación | `shared_preload_libraries` y reinicio del servidor; worker superusuario; base de control `postgres` por clúster | El Postgres de la plataforma es compartido: reiniciarlo tumba todas las apps y rompe el aislamiento por base y rol |
| Conexiones | Hasta ~39 conexiones propias por defecto | El clúster tiene `max_connections=200` repartidas entre todas las apps |
| Qué es un paso | Solo SQL o `df.http`; para código propio sugiere exponerlo detrás de un endpoint HTTP | Nuestros pasos son Python (cliente HTTP del kit, Dynamics, guardia, turno, buscar antes de crear) |
| Reintentos | Un `df.http` con 5xx o error de red "puede reintentarse" | ADR-005: una llamada no idempotente que pudo llegar nunca se repite a ciegas |
| Reanudar | No hay "reanudar desde el paso X" | Es justo el caso que buscamos |
| Trazas | Solo traza en el log del servidor; sin OpenTelemetry | ADR-002: todo se ve en Logfire |

Se reconsidera si dejamos el Postgres compartido (por ejemplo, una base administrada propia) o cuando deje de estar
en preview.

También se miró **DBOS Transact**, una librería de Python sobre tablas de Postgres que no necesita extensión. Ofrece
`recv`/`send`, temporizadores, colas con límites de concurrencia, `fork_workflow` para reanudar desde un paso y
OpenTelemetry. Se descartó porque reemplaza el diseño de entregas del hub y trae su propio pool y esquema.

**Decisión del dueño:** si se construye, será un motor propio dentro del kit. Tomaría de `pg_durable` y DBOS lo
bueno (resultado guardado por paso, señales, temporizadores, reanudar) y se apoyaría en el patrón del outbox que el
kit ya tiene (`omniflux_kit.outbox`).

Fuentes:
[README](https://raw.githubusercontent.com/microsoft/pg_durable/main/README.md),
[guía de usuario](https://raw.githubusercontent.com/microsoft/pg_durable/main/USER_GUIDE.md),
[especificación en PGXN](https://www.pgxn.org/dist/pg_durable/docs/pg_durable_spec.html),
[anuncio de Microsoft](https://techcommunity.microsoft.com/blog/adforpostgresql/introducing-durable-functions-in-postgresql/4526821),
[introducción de F. Pachot](https://dev.to/franckpachot/getting-started-with-pgdurable-durable-workflows-inside-postgresql-3980),
[DBOS Transact](https://github.com/DBOS-project/dbos-transact-py).

## Qué se puede aplicar ya, sin módulo nuevo

- **Ninguna conexión a la BD abierta durante una llamada externa:** una transacción corta para tomar el trabajo y otra
  corta para guardar el resultado. Así funcionan ya `OutboxStore.claim` y `OutboxStore.complete/fail`.
- **Conexiones perezosas:** cada cliente se abre con `async with` solo dentro del paso que lo usa; un solo
  `HttpClient` por destino en el proceso.
- **Buscar antes de crear** y nunca reintentar a ciegas una llamada no idempotente (ADR-005).

## Diseño propuesto

Resultado: una primitiva genérica, `omniflux_kit.runs`. El hub la usaría para sus entregas (cada entrega sería una
corrida) y Omnipax y OmniTrax podrían usarla en sus flujos locales.

### Pasadas y conexiones

1. **Un paso es una unidad durable.** Su salida es un modelo Pydantic declarado por paso, se guarda con
   `model_dump(mode="json")` y nunca lleva secretos. Un paso terminado no se vuelve a correr, salvo que una persona
   reanude la corrida desde un paso anterior.
2. **Ninguna conexión a la BD abierta mientras un paso habla con un tercero.** Cada pasada sigue este orden:
   - Transacción corta A: reclama la corrida (`FOR UPDATE SKIP LOCKED` y `lock_token`) y lee las salidas previas.
   - Sin transacción: abre los recursos del paso.
   - Transacción cortísima: renueva el candado y marca `in_flight_step` y `in_flight_at`.
   - Corre el cuerpo del paso con `asyncio.timeout(step_timeout)`: 2 min por defecto, siempre menos que el candado
     de 5 min.
   - Cierra los recursos.
   - Transacción corta B: verifica el candado, guarda la salida, limpia `in_flight` y decide el estado. Un hook
     `on_checkpoint(session, …)` deja que el sistema escriba sus propias tablas en esa misma transacción.
3. **Recursos por paso, abiertos al usarse y cerrados siempre.**
   - Cada paso declara lo que necesita en `needs=(...)`. El runner abre solo eso con un `AsyncExitStack`, como
     `Depends` con `yield` de FastAPI, y lo cierra en un `finally`, también si hay cancelación.
   - Nada se conecta al inicio de la corrida.
   - HTTP: el recurso presta el `HttpClient` único por destino del proceso; no crea un cliente por paso.
   - Las conexiones a BD de terceros se abren y cierran dentro del paso. Los tokens viven en `TokenCache`.
   - Cada recurso tiene su semáforo (`max_concurrent`).
4. **Concurrencia declarada.**
   - N corridas por worker, con `TaskGroup` y un semáforo.
   - Pool de SQLAlchemy con `pool_size` fijo, `max_overflow=0` y N ≤ `pool_size − 1`, porque `read_with_poll` de
     pgmq retiene una conexión.
   - El ritmo hacia Dynamics lo marca el turno (ADR-004).
   - Apagado ordenado: el worker deja de reclamar y deja terminar los pasos en curso dentro de `step_timeout`.

### Idempotencia y fallos (el runner aplica ADR-005, no el paso)

5. **Clave única por corrida:** `{flujo}:{agregado}:{rev}`, por partición. Si `start` recibe una clave que ya existe,
   devuelve la corrida existente cuando el hash de la entrada coincide y lanza `KeyConflict` cuando difiere.
6. **Clave por paso:** `ctx.step_key = "{run.key}:{step}"` sirve como referencia o clave en el destino. Se conserva al
   reanudar, de modo que un destino que deduplica nunca crea dos veces. `resume(..., new_generation=True)` añade
   `:g{n}` para un reenvío intencional.
7. **Buscar antes de crear:** un paso no idempotente declara `find`, o declara `findable=False` de forma explícita. El
   runner llama `find` antes de cada intento de ese paso (ADR-005 §4). Si encuentra el documento, guarda eso como
   salida (`found`).
8. **El paso no decide si reintentar:** lo decide el runner con `outcomes.next_step(outcome, reach,
   idempotent=step.idempotent)`, a partir de `NoResponse`, `DynamicsError` o `Reject`.
   - Excepción inesperada, timeout o cancelación: en un paso no idempotente, `unconfirmed`; en uno idempotente,
     reintento con backoff.
   - Si al reclamar encuentra `in_flight_step` (una pasada murió a medio paso): si el paso es idempotente, lo repite;
     si tiene `find`, busca; si no, `unconfirmed`.
9. **Intentos por paso:** `attempts`, `throttled` y `first_attempt_at` se reinician cada vez que se guarda un paso.
   Una pasada que solo espera no cuenta como intento; si contara, una corrida que esperó 20 h moriría por `max_age`
   en su primer error transitorio.

### Esperar datos, señales y reanudar

10. **Estados propios** (`RunStatus`): `queued`, `running`, `waiting` (destino o agente ausente), `blocked` (falta un
    dato que trae otro sistema), `done`, `simulated`, `unconfirmed`, `rejected`, `dead` y `discarded`. Llevan su
    propio CHECK y su índice de cola, que cubre `queued`, `running` con candado vencido y `waiting`/`blocked` con
    `wake_at` vencido. No se reutiliza `after_failure(WAIT)`, que es el camino del 429.
11. **Esperar un dato:** el paso devuelve `Wait(key, recheck, give_up_after)`.
    - La corrida queda `blocked` con `waiting_for=key`, `blocked_since` y `wake_at=now+recheck`.
    - `wait_deadline` se fija en el primer `Wait` y no cambia en las revisiones siguientes.
    - Al despertar, el paso vuelve a consultar el origen o lee `ctx.signal(key)`.
    - Si pasa `wait_deadline`, la corrida queda `dead` con `reason=data_never_arrived`; una persona puede
      reintentarla.
12. **Señales:**
    - `signal(key, data)` guarda el último valor de la señal (upsert; `received_at` se actualiza), despierta las
      corridas `blocked` que esperan esa clave y envía un mensaje por pgmq.
    - Tanto `signal` como el paso a `blocked` toman `pg_advisory_xact_lock(hash(partición, key))`; así no hay carrera
      bajo READ COMMITTED.
    - Una señal solo despierta una corrida si `received_at > blocked_since`; esto evita un bucle que la despierte sin
      parar.
    - El barrido de 30 s también despierta las corridas cuya señal ya llegó.
    - Las señales se guardan 90 días, como los intentos.
13. **Reanudar:** `resume(run, from_step, by, confirmed_absent=False, new_generation=False)`.
    - Solo se permite si la corrida no está `running`, igual que `DISCARDABLE` en el outbox.
    - Marca como reemplazadas, sin borrarlas, las salidas desde ese paso según `step_index`. Deja la corrida
      `queued` en `from_step`, reinicia los intentos y registra `resumed_by` y `resumed_at`.
    - Si en el tramo hay un paso no idempotente sin `find`, exige `confirmed_absent=True`: una persona verificó el
      destino.
    - Además están `retry` (reanudar en el paso actual) y `discard`.
14. **FIFO por agregado (opcional), como en el outbox:** una corrida `blocked` o `waiting` detiene las siguientes de
    su agregado. Que una revisión nueva reemplace a una vieja que sigue esperando queda fuera de esta versión.
15. **Versiones de flujo:**
    - Cada corrida guarda su `flow_version`.
    - Cambiar, quitar o reordenar pasos exige una versión nueva. El registro conserva la versión vieja mientras le
      queden corridas abiertas.
    - Una corrida cuya versión ya no está registrada queda `dead` con `reason=flow_version_missing`.

### Trazabilidad (complementa ADR-002; `step` ya está en `BUSINESS_ATTRIBUTES`)

16. **Spans en el nivel `business`:**
    - `run.finished`, al llegar a `done`, `simulated`, `unconfirmed`, `rejected` o `dead`.
    - `run.blocked`, al empezar a esperar un dato.
    - `run.resumed`, cada vez que una persona reanuda.

    **Sin span por paso:** rompería el presupuesto de ADR-002 §6 y `test_observability.py`.

    **Otros niveles y trazas:**
    - En el nivel `calls` siguen solo los `call_span` del `HttpClient`.
    - El `traceparent` se guarda en la corrida y cada pasada se cuelga de él.
    - Un barrido sin trabajo no emite nada.

### API (forma, no definitiva)

```python
class EnrichAndDeliver(Flow[OrderIn]):
    name, version = "order.enrich_and_deliver", 1
    steps = (
        Step("customer", Customer, needs=(erp,), idempotent=True),
        Step("prices", Prices, needs=(datalake,), idempotent=True),          # puede devolver Wait(...)
        Step("create", Created, needs=(erp,), idempotent=False, find=True),
        Step("notify", Notified, needs=(hub,), idempotent=True),
    )

    async def step(self, name: str, ctx: StepContext[OrderIn]) -> BaseModel | Wait: ...
    async def find(self, name: str, ctx: StepContext[OrderIn]) -> BaseModel | None: ...


@resource(max_concurrent=4)
async def erp(scope: ResourceScope) -> AsyncIterator[DynamicsClient]: ...   # yield; el cierre está garantizado
```

### Modelo de datos (mixins; cada sistema declara sus tablas, como con `OutboxMixin`)

- `RunMixin`: `flow`, `flow_version`, `key`, `input` JSONB, `input_hash`, `mode`, `status`, `current_step`,
  `step_index`, `in_flight_step`, `in_flight_at`, `wake_at`, `waiting_for`, `blocked_since`, `wait_deadline`,
  `attempts`, `throttled`, `first_attempt_at`, `lock_token`, `locked_until`, `traceparent`, `reason`, `last_error`,
  `generation`, `resumed_by`, `resumed_at`, `finished_at`; agregado y secuencia opcionales; columnas de partición.
- `RunStepMixin`: `run_id`, `step`, `step_index`, `output` JSONB, `status` (`done|simulated|found`), `finished_at`,
  `superseded_at`; índice único parcial sobre (`run_id`, `step`) con `WHERE superseded_at IS NULL`.
- `RunSignalMixin`: `key` (única por partición), `data` JSONB, `received_at`.

## Archivos (cuando se retome)

**Nuevos en `packages/kit/src/omniflux_kit/runs/`:**
- `model.py`: los mixins y `runs_table_args`, con el patrón de `outbox/store.py`.
- `status.py`: `RunStatus` y sus conjuntos.
- `flow.py`: `Flow`, `Step`, `StepContext`, `Wait` y `Reject`, con validación al registrar.
- `resources.py`: `@resource`, `ResourceScope` y los semáforos.
- `store.py`: `RunStore` con `start`, `claim`, `renew`, `checkpoint`, `block`, `fail`, `signal`, `resume`, `retry`
  y `discard`. Reutiliza `DeliveryPolicy` y el patrón `claim`/`held` del outbox.
- `runner.py`: `Runner.run_once`, `drain` y `serve`, con apagado ordenado y los spans de la regla 16.

**Dobles de prueba** en `omniflux_kit.testing`: un recurso que cuenta aperturas y cierres, y un flujo de ejemplo.

**Archivos que se tocan:**
- `omniflux_kit/__init__.py`.
- `docs/adr/ADR-008`: esta propuesta, ya aceptada, y lo que añade a ADR-002 y ADR-005.
- `docs/DISENO.md`, `skills/omniflux-kit/SKILL.md` y `CHANGELOG.md`.
- Las versiones: un módulo nuevo es una versión menor, y el plan de fases se ajusta según dónde esté el motor en
  ese momento.

## Verificación (cuando se retome)

TDD en `packages/kit/tests/test_runs.py` (pruebas unitarias) y en `test_runs_postgres.py` (Postgres desechable con
pgmq, usando `OMNIFLUX_TEST_DATABASE_URL`):

- **Pasos e idempotencia de la corrida:**
  - Un paso terminado no se repite.
  - La salida del paso 1 llega tipada al paso 3.
  - Un `start` duplicado devuelve la misma corrida.
- **Conexiones y recursos:**
  - Con N=1, `engine.pool.checkedout() == 0` dentro del cuerpo del paso.
  - Solo se abren los recursos de `needs`, y se cierran con éxito, excepción, timeout y cancelación.
- **Fallos de un paso:**
  - Con `in_flight` tras una muerte simulada: un paso idempotente se repite; uno con `find` encuentra el documento y
    no lo duplica; uno sin `find` queda `unconfirmed`.
  - Un paso no idempotente con `NoResponse`, timeout o excepción queda `unconfirmed` y nunca se reintenta.
- **Esperas y señales:**
  - `Wait` lleva a `blocked` sin contar intentos.
  - La señal funciona si llega antes, después o al mismo tiempo que el `Wait`, sin bucle.
  - `recheck` vuelve a consultar el origen, y `wait_deadline` lleva a `dead`.
  - Un error transitorio después de 20 h de espera no mata la corrida por `max_age`.
- **Reanudar:**
  - `resume` desde el paso 2 reemplaza los pasos 2..n y conserva el 1.
  - Se rechaza si la corrida está `running`.
  - Exige `confirmed_absent` cuando corresponde, y `generation` cambia la clave.
- **Concurrencia:**
  - Dos workers concurrentes nunca corren la misma corrida.
  - Se respeta el FIFO por agregado.
  - Se respetan los límites de recurso con 50 corridas.
- **Presupuesto de Logfire:**
  - Una corrida de 4 pasos en `business` da como máximo 2 spans y 0 logs.
  - En `calls`, un span más por llamada.
  - Un barrido ocioso, nada.
- **Suite completa:** `scripts/check.sh` en verde.
