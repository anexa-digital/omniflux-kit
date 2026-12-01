# ADR-005: Reglas de entrega

- Estado: Aceptado (2026-12-01).

## Decisión

1. **Qué significa una respuesta** (`omniflux_kit.outcomes.Outcome`): 2xx `ok`; sin respuesta, 408 o 5xx
   `transient`; 429 `throttled`; 401 `token`; 403 `permission`; otro 4xx `business`.
2. **Si la llamada salió** (`Reach`): `not_sent` (no hubo conexión: reintentar no duplica nada), `no_answer` (salió y
   nada dice cómo terminó) y `answered`.
3. **Matriz** (`next_step`), probada caso por caso:
   - `not_sent` → reintentar; `throttled` → esperar lo que diga `Retry-After` (las tres primeras esperas no cuentan
     como intento); `token` → renovar el token y repetir una vez.
   - `no_answer` o `transient`: si la llamada es idempotente (lectura, o escritura con clave de idempotencia que el
     destino respeta), reintentar; si no, **`unconfirmed`**. Una llamada no idempotente nunca se repite a ciegas.
   - `business` → `rejected` (una persona corrige y reintenta o descarta); `permission` → `dead` (configuración).
4. **Buscar antes de crear** en cada paso de escritura. Un `unconfirmed` se reintenta solo si el flujo puede buscar
   el documento en el destino y no lo encuentra; si no puede buscarlo, espera a una persona.
5. **Estados**: `queued → sending → delivered | simulated`, más `waiting` (el destino o el agente no están),
   `blocked` (falta algo que otro documento trae), `unconfirmed`, `rejected`, `dead`, `discarded`.
6. **Espera y rendirse** (`DeliveryPolicy`): 1, 5, 15, 60, 240 y 720 min con ±20 %; muerto a los 8 intentos o a las
   24 h; candado de 5 min. Los valores son de la política, no constantes sueltas.
