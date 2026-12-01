# ADR-003: Contrato de eventos, firma, ingesta y callbacks

- Estado: Aceptado (2026-12-01).

## Decisión

1. **Qué lleva un evento**: un documento de negocio con los códigos del ERP ya resueltos por el sistema que lo
   emite; ni un evento de dominio crudo ni el cuerpo que espera el destino.
2. **Sobre** (`omniflux_kit.contracts.Envelope`, Pydantic, `extra="forbid"`): `id`, `source`, `tenant`, `company`,
   `type`, `version`, `aggregate_type`, `aggregate_id`, `sequence`, `idempotency_key`
   (`{aggregate_type}:{aggregate_id}:rev:{n}:{action}`), `occurred_at`, `mode` (`live`, `dry_run`, `shadow`),
   `traceparent`, `payload`. Dinero como texto decimal, fechas como `YYYY-MM-DD`.
3. **Versionado**: un cambio aditivo conserva la versión; uno que rompe registra un modelo nuevo con la versión
   siguiente junto al anterior. `ContractRegistry` exige que cada modelo de contenido sea `extra="forbid"` y
   congelado. Cada (tipo, versión) tiene un sobre dorado que prueban el productor y el hub.
4. **Firma** Standard Webhooks en ambos sentidos: HMAC-SHA256 de `id.timestamp.cuerpo`, cabeceras `webhook-id`,
   `webhook-timestamp`, `webhook-signature`, tolerancia de 5 min, hasta dos secretos activos por sentido para rotar.
5. **Ingesta** `POST /v1/events`: 202 aceptado, 200 duplicado (misma clave y mismo contenido), 409 misma clave con
   otro contenido, 422 esquema inválido (estos dos dejan el evento `rejected` en el borde y piden una persona),
   401 firma inválida (`dead`: configuración), 429 y 5xx reintentar.
6. **Callbacks** del hub al sistema, con la misma firma: `delivery.updated`, `sales_order.erp_state`,
   `masterdata.batch`, `winbox.order.dates`; FIFO por agregado, con su propio outbox en el hub.
7. **Comandos del borde**: `POST /v1/deliveries/{id}/retry|discard`; reenvío de maestros
   `GET /v1/masterdata/{entity}?after_version=`.
