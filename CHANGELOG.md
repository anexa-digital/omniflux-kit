# Cambios

## v0.1.1 — 2026-12-12

- **`DynamicsClient.pages(top=...)`**: una lectura larga puede pedir solo las primeras filas (una muestra que
  necesita `expand` u `orderby`, que `rows` no tiene).
- **Una respuesta sin su lista de filas es un fallo** (`DynamicsError` `erp_answer_not_rows`, transitorio), no una
  lectura vacía: `rows`, `find`, `every` y `pages` ya no devuelven cero filas cuando Dynamics responde 200 con un
  cuerpo que no trae `value`. Quien compara lo que tiene con lo que hay en Dynamics no da nada por borrado.
- **El repo es público**: instalar el kit ya no pide credencial de GitHub, ni en el servidor, ni al construir una
  imagen, ni en CI. La licencia sigue siendo propietaria (`LICENSE`).
- **`scripts/use-kit.sh`** funciona contra la etiqueta: instala `git` en el contenedor (la imagen `uv` slim no lo
  trae y `uv` lo usa para fuentes git) y monta el repo entero, así un proyecto en un subdirectorio (`cloud/` de
  OmniTrax) ve sus fuentes por ruta (`../contracts`). Comprueba la etiqueta antes de reescribir `pyproject.toml`,
  distingue «no llego al repo» de «la etiqueta no existe» y acepta etiquetas anotadas. Ya no monta
  `~/.git-credentials`. Los consumidores vuelven a copiarlo.
- `docs/ADOPCION.md`: qué necesita un `Dockerfile` (solo `git`) y la diferencia de cookies del `TestClient` con httpx2.

## v0.1.0 — 2026-12-01

Primera versión: lo genérico cosechado de dos sistemas, con sus pruebas. Fase 0a del plan de Omniflux.

- **`omniflux_kit.http.HttpClient`** sobre httpx2: un cliente por destino, ritmo por llamadas por minuto, cada llamada
  entregada como `Call` (cuerpos acotados, nunca cabeceras ni formularios), `NoResponse` dice si la llamada salió. No
  reintenta nada por su cuenta.
- **`omniflux_kit.outcomes`**: `Outcome`, `Reach` y `next_step`, la matriz de ADR-005 (una llamada no idempotente
  que pudo llegar nunca se repite a ciegas: `unconfirmed`).
- **`omniflux_kit.secret_box`**: el `info` de HKDF es parámetro; lee los cifrados que ya guardan los sistemas
  (probado con vectores de ambos).
- **`omniflux_kit.observability`**: niveles `off`/`business`/`calls`/`debug`, sobrecargas por alcance que vencen,
  `business_span`/`business_event`/`call_span` y el sampler que aplica el nivel (ADR-002), con prueba de presupuesto.
- **`omniflux_kit.contracts`**: `Envelope` y `ContractRegistry` (ADR-003).
- **`omniflux_kit.webhooks`**: Standard Webhooks con rotación de secretos y ventana de 5 min.
- **`omniflux_kit.pgmq`** (extra `[sql]`): cliente SQL de pgmq 1.10 con `read_with_poll`.
- **`omniflux_kit.outbox`**: reglas de entrega (`DeliveryPolicy`, `after_failure`), `OutboxMixin` +
  `outbox_table_args` + `OutboxStore` (FIFO por agregado, candado que vence, reintentar y descartar) y `Relay` (entrega
  firmada al hub).
- **`omniflux_dynamics`**: `DynamicsClient` (token, `rows`, `find`, `one`, `every`, `pages`, `create`, `service`),
  `DynamicsError` con `outcome` y `reach`, guardia de ambiente, utilidades OData y `DynamicsStub`.
