# ADR-002: Observabilidad compacta por niveles

- Estado: Aceptado (2026-12-01).
- Contexto: el dueño pidió que Logfire sea compacto, con lo estrictamente necesario para observar el negocio, y
  configurable por niveles.

## Decisión

1. **Cuatro niveles** (`omniflux_kit.observability.Level`), de menos a más:

   | Nivel | Qué se emite |
   |---|---|
   | `off` | Nada. |
   | `business` (por defecto en todos los ambientes) | Un span por hecho de negocio (evento recibido o rechazado; entrega terminada en `delivered`, `simulated`, `unconfirmed`, `rejected` o `dead`; callback entregado o atascado; trabajo del agente terminado; lote de maestros aplicado) y los logs `warning` o peores. |
   | `calls` | Además, un span por llamada externa (Dynamics, Winbox, webhooks, hub): método, destino, entidad, estado HTTP, duración. |
   | `debug` | Además, la instrumentación automática (FastAPI, httpx2, SQLAlchemy) y los logs `info` y `debug`. Solo temporal. |

2. **Dónde se configura**: el nivel base por proceso en la configuración (`OBSERVABILITY_LEVEL`), y **sobrecargas
   por alcance** (`connection`, `flow`, `system`, `agent`) con vencimiento obligatorio de máximo 24 h. En el hub
   viven en `hub.observability_override`, se ponen desde la consola, se auditan y se releen cada 30 s; el agente
   recibe su nivel en la respuesta del latido. Nada exige reiniciar.
3. **Mecanismo**: un sampler de cabecera de OpenTelemetry (`LevelSampler`, pasado a Logfire como
   `SamplingOptions(head=...)`) decide cada span al nacer según el nivel efectivo del contexto (`scope()` lo fija
   por alcance con un `ContextVar`) y la marca que llevan los spans del kit (`omniflux.tier = business | call`). Lo
   que no lleva marca es instrumentación automática o log: pasa solo en `debug`, salvo los logs `warning` o peores.
   Las instrumentaciones se instalan siempre; el sampler decide.
4. **Spans de negocio** solo con `business_span(name, **attrs)`; los atributos permitidos son una lista cerrada
   (sistema, empresa, tipo, versión, agregado, flujo, paso, resultado, clave externa, intentos, conexión, modo).
   Un atributo fuera de la lista es un error de programación.
5. **Reglas de ruido** en cualquier nivel: un bucle que no encuentra trabajo no emite nada; nunca cuerpos, cabeceras,
   secretos ni datos personales (el detalle de cada llamada se guarda en la base, no en Logfire);
   `instrument_pydantic` apagado; las sondas de salud excluidas.
6. **Presupuesto probado**: en `business` una entrega completa produce como máximo 2 spans y ningún log; en `calls`,
   uno más por llamada; una pasada ociosa, ninguno.
7. **Alertas** de Logfire solo sobre señales de negocio: `dead` o `unconfirmed`, callbacks atascados más de 15 min,
   turno detenido por 429 más de 10 min, agente sin latido más de 10 min en horario laboral.

## Consecuencias

- Un span de negocio puede quedar sin su padre (la petición HTTP descartada en `business`); Logfire lo muestra como
  raíz de su traza, que conserva el `traceparent` del borde.
- Diagnosticar exige subir el nivel de un alcance por un rato, no de todo el servicio.
