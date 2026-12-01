# ADR-006: Agente local para lo que solo se alcanza desde la red del cliente

- Estado: Aceptado (2026-12-01).

## Decisión

1. Winbox, el sistema de producción heredado y la báscula solo se alcanzan desde la red del cliente: un **agente
   local** (tarea de Windows, sin Docker en planta) saca trabajo del hub; solo HTTPS saliente.
2. **Protocolo**: `POST /v1/agent/jobs/claim {capabilities, wait_s: 25}` → trabajos con `lease_token` (arriendo de
   120 s) o 204; `POST /v1/agent/jobs/{id}/result {lease_token, outcome: done|refused|not_sent|no_answer, calls[]}`,
   idempotente por token; `POST /v1/agent/heartbeat`, cuya respuesta trae el nivel de observabilidad del agente.
3. **Ejecutor tonto con allow-list local**: `http` a destinos nombrados y `sql_query` con consultas nombradas de solo
   lectura; nunca SQL que venga de la nube. Las credenciales locales no salen de la red del cliente.
4. Cada paso de un flujo que pasa por el agente es un trabajo; la máquina de estados vive en el hub. Un POST sin
   respuesta es `unconfirmed`: se vuelve a correr la consulta de existencia y solo se reenvía si sigue ausente.
5. Agente caído: las entregas quedan `waiting` sin contar intentos; alerta si el latido pasa de 10 min en horario
   laboral.
