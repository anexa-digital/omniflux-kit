# ADR-007: Despliegue en la plataforma compartida y caminos de red

- Estado: Aceptado (2026-12-01).

## Decisión

1. Una imagen (Python 3.14) con tres procesos: `omniflux-api` (256 MB: ingesta, agente, maestros, comandos,
   consola), `omniflux-worker` (384 MB: bucles asyncio) y `migrate`. Base `omniflux` en el Postgres compartido, roles
   `omniflux_migrator` y `omniflux_app`.
2. **Borde ↔ hub por HTTPS público** (Cloudflare → Caddy) en ambos sentidos, sin red Docker compartida entre apps:
   el agente y los servicios externos necesitan ese camino de todos modos. Los outbox de ambos lados hacen inofensivo
   un corte. Reserva si el WAF estorba: sitio interno de Caddy restringido a la red de la plataforma (no se construye
   en v1). Consola solo por la red privada.
3. Alta en la plataforma: app `omniflux`, redes `omniflux_db` 10.90.50.0/24 y `omniflux_edge` 10.90.51.0/24, una
   línea en `pg_hba.conf`, un fragmento de Caddy.
4. Las migraciones del motor viajan dentro de `omniflux` y son dueñas del esquema `hub`; el repo del cliente tiene su
   propia rama de Alembic y tabla de versiones, y nunca edita tablas del motor.
5. Cada sistema elige su ruta por capacidad (`local`, `shadow`, `hub`) y el camino viejo sigue disponible hasta que
   el nuevo se pruebe; un solo escritor por agregado (no se cambia la ruta con filas pendientes en la cola vieja).
