# ADR-004: Transporte en Postgres, motor, FIFO por agregado, turno y guardia

- Estado: Aceptado (2026-12-01).

## Decisión

1. **pgmq solo despierta; la verdad vive en tablas.** La ingesta inserta el evento y sus entregas y envía un mensaje
   a `hub_dispatch` en la misma transacción. El worker lee, borra el mensaje y reclama sobre las tablas. Un barrido
   cada 30 s recupera lo que un mensaje perdido no despertó. Colas: `hub_dispatch`, `hub_callback`. Sin NATS ni
   `pg_durable` en v1.
2. **Outbox genérico transaccional en cada sistema** (`omniflux_kit.outbox`): el evento se escribe en la transacción
   del hecho de negocio; un relevo lo entrega firmado al hub.
3. **FIFO por agregado**: se reclama el evento más antiguo cuyo turno llegó y que no tiene uno anterior de su
   agregado sin terminar; `FOR UPDATE SKIP LOCKED` y un candado que vence (un worker muerto suelta su trabajo).
4. **Un turno global por ambiente de Dynamics** entre todos los sistemas, con prioridades: escrituras de documentos >
   maestros > lectura de vuelta > importaciones. Un 429 hace esperar a todos. Las lecturas usan como máximo la mitad
   del presupuesto mientras haya escrituras pendientes.
5. **Guardia de ambiente única** (`omniflux_dynamics.guard`): un servidor que no es producción solo llama a hosts de
   sandbox o de prueba; producción nunca llama a un sandbox; un stub solo cuenta en desarrollo y pruebas, y su
   dirección viene del proceso, nunca de la configuración de un tenant.
6. **Sin RLS en el esquema `hub` en v1**: no hay sesiones de usuario final; cada fila lleva `org_id` y una prueba de
   arquitectura exige el filtro.
