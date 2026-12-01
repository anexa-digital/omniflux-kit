# Omniflux — documento de diseño

Estado: aprobado por el dueño el 2026-12-01. Las decisiones están en `docs/adr` (ADR-001 a ADR-007); este documento
las junta en una lectura y dice qué contiene cada versión del kit.

## Para qué

Omnipax, OmniTrax (y OmniLox cuando exista) integran cada uno por su cuenta con los mismos destinos de un cliente
(Dynamics 365 Finance & Operations, Winbox). Hoy hay cinco clientes de Dynamics distintos, varias implementaciones
del mismo documento, nadie coordina el ritmo de llamadas entre sistemas, las credenciales están repartidas y solo
algunos buscan antes de crear. Omniflux es un servicio central pequeño que es el único que habla con esos destinos:
cada sistema emite hechos de negocio desde un outbox genérico y recibe resultados por webhook.

Todo lo genérico vive en este repositorio, propiedad de Anexa Digital, y llega a cada consumidor por etiqueta de
Git, como `@anexa/ui`. El repositorio de cada cliente guarda solo lo específico de ese cliente.

## Capas

| Capa | Dónde | Contiene |
|---|---|---|
| Kit (Anexa, sin producto ni cliente) | `anexa-digital/omniflux-kit` (este repo) | Las cuatro distribuciones de abajo |
| Productos | `omnipax`, `omnitrax` | Dominio, su outbox, pantallas y los contratos de los eventos que emiten |
| Cliente | `anexa-digital/omniflux-<cliente>` | Flujos, nombres de entidades propias del cliente, mapeos, homologaciones, despliegue |

| Distribución | Módulo | Versión | Contenido |
|---|---|---|---|
| `omniflux-kit` | `omniflux_kit` | 0.1 | Cliente HTTP base, clasificación de resultados, SecretBox, observabilidad, pgmq, sobre y registro de contratos, firma de webhooks, outbox genérico y su relevo, reglas de entrega, utilidades de prueba |
| `omniflux-dynamics` | `omniflux_dynamics` | 0.1 | Cliente de Dynamics 365 F&O: Entra, OData, servicios propios, ritmo, guardia de ambiente, registro de llamadas, stub |
| `omniflux` | `omniflux` | 0.2 | Motor del hub: esquema `hub`, ingesta, despacho, turno, callbacks, maestros, lectura de vuelta, trabajos del agente, API y consola |
| `omniflux-agent` | `omniflux_agent` | 0.2 | Agente local: extracción de trabajos, ejecutor con allow-list, instalador de tarea de Windows |

Los cuatro comparten una sola etiqueta `vX.Y.Z` (ADR-001). Un consumidor instala cada uno con
`{ git = "https://github.com/anexa-digital/omniflux-kit", tag = "vX.Y.Z", subdirectory = "packages/<dir>" }`.

## Stack

FastAPI, uv, Python 3.14 (única versión), httpx2 (único cliente HTTP), Pydantic v2 (todo lo que cruza un borde,
`extra="forbid"`), SQLAlchemy async + asyncpg + Alembic, pgmq 1.10, Logfire (única observabilidad). Sin `httpx`,
`requests`, `aiohttp`, `respx` ni `pytest-httpx` en el kit. Detalle en ADR-001.

## `omniflux_kit` (v0.1)

| Módulo | Qué da |
|---|---|
| `outcomes` | `Outcome` (qué significa una respuesta: `ok`, `transient`, `throttled`, `token`, `business`, `permission`), `Reach` (si la llamada salió: `not_sent`, `no_answer`, `answered`) y `next_step()`, la matriz que decide si se reintenta. Una llamada no idempotente que salió y no tiene respuesta nunca se reintenta: queda `unconfirmed`. |
| `http` | `HttpClient` sobre httpx2: un cliente por destino, ritmo por llamadas por minuto, tiempo límite, registro de cada llamada (`Call`, con cuerpos acotados y nunca cabeceras), span de nivel `calls`. No reintenta nada por su cuenta. |
| `secret_box` | AES-256-GCM con clave derivada por HKDF; el `info` es parámetro, así lee los cifrados que ya guardan Omnipax y OmniTrax. |
| `observability` | Niveles `off`/`business`/`calls`/`debug`, `configure()`, `business_span()`, `call_span()`, `LevelBook` con sobrecargas por alcance que vencen, y el sampler que aplica el nivel (ADR-002). |
| `contracts` | `Envelope`, `ContractRegistry` (tipo + versión → modelo Pydantic), `idempotency_key()`. |
| `webhooks` | Firma y verificación Standard Webhooks (HMAC-SHA256, tolerancia 5 min, varios secretos activos para rotar). |
| `pgmq` | Cliente de pgmq en SQL: `send`, `read`, `read_with_poll`, `set_vt`, `delete`, `archive`, `metrics`. Extra `[sql]`. |
| `outbox` | `rules` (estados, espera, rendirse), `OutboxMixin` + `OutboxStore` (encolar en la transacción del negocio, reclamar FIFO por agregado con candado que vence) y `Relay` (entrega firmada al hub). Extra `[sql]` para la parte de base. |
| `testing` | `RecordingTransport` sobre `httpx2.MockTransport`, captura de spans por nivel, firmas de prueba. |

## `omniflux_dynamics` (v0.1)

`Connection` (Pydantic, secreto como `SecretStr`), `DynamicsClient` sobre `HttpClient`: `token()`, `rows()`,
`one()`, `every()`, `pages()`, `find()`, `create()`, `service()`; `DynamicsError` con `code`, `outcome` y `reach`.
`guard.instance_problem()`: un servidor que no es producción solo llama a hosts de sandbox o de prueba, y producción
nunca llama a un sandbox. `odata`: `quoted()`, `query_path()`, `dumps()` (decimales exactos), `error_text()`.
`testing.DynamicsStub`: un Dynamics en memoria (token, OData por entidad, servicios propios, fallos programados)
para pruebas y para el `ERP_STUB_URL` de los servidores de prueba.

## Reglas que no se negocian

- Buscar antes de crear en cada paso de escritura; un POST sin respuesta es `unconfirmed` y solo se reenvía si el
  flujo puede buscarlo y no lo encuentra (ADR-005).
- La guardia de ambiente: el servidor de pruebas nunca llama a producción (ADR-004, `omniflux_dynamics.guard`).
- Un turno por ambiente de Dynamics entre todos los sistemas (ADR-004).
- Contratos versionados y probados con sobres dorados en los tres repos (ADR-003).
- Observabilidad compacta: por defecto solo el negocio (ADR-002).
- Frontera de vocabulario: el código del kit no nombra clientes ni productos; una prueba lo verifica. Cada archivo
  lleva la cabecera de derechos de autor de Anexa Digital; otra prueba lo verifica.

## Publicar y consumir

Publicar: subir la versión de las cuatro distribuciones, escribir `CHANGELOG.md`, `git tag vX.Y.Z`, `git push
origin master --tags`. Consumir: `scripts/use-kit.sh vX.Y.Z` en el consumidor (copia de `scripts/use-kit.sh` de este
repo): reescribe la etiqueta en `pyproject.toml`, `uv lock --upgrade-package`, falla si el commit fijado no es el de
la etiqueta (`git ls-remote`), `uv sync --locked`.

## Fases

| Fase | Contenido | Etiqueta |
|---|---|---|
| 0a | `omniflux_kit` + `omniflux_dynamics` cosechados de Omnipax y OmniTrax con sus pruebas; licencia, cabeceras, CI, changelog, `use-kit.sh`, skill. Ambas apps instalan la etiqueta en una rama y pasan sus pruebas. | v0.1.0 |
| 0b | Motor `omniflux` + `omniflux-agent`; repo del cliente con registro vacío; alta en la plataforma; un evento firmado de cada borde vuelve como callback | v0.2.0 |
| 1–6 | Envío de pedidos de Omnipax, lectura de vuelta, maestros, escrituras de OmniTrax, agente y Winbox, limpieza | v0.3+ |

Propuestas aplazadas (no aceptadas; se retoman cuando un flujo concreto las necesite):
`docs/propuestas/corridas-durables-por-pasos.md` (pasos durables, esperar datos, reanudar desde un paso; evaluación
de `pg_durable`).
