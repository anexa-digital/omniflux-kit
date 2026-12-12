# omniflux-kit

Kit de integración de Anexa Digital: lo genérico que comparten los sistemas de Anexa y el hub Omniflux. El código es
público y la licencia es propietaria (`LICENSE`).

| Distribución | Para qué |
|---|---|
| `omniflux-kit` | Cliente HTTP (httpx2), resultados y reintentos, SecretBox, observabilidad por niveles, contratos de eventos, webhooks firmados, pgmq, outbox genérico y relevo |
| `omniflux-dynamics` | Cliente de Dynamics 365 F&O con guardia de ambiente y stub en memoria |

Diseño: `docs/DISENO.md`. Decisiones: `docs/adr`. Cómo adoptarlo: `docs/ADOPCION.md`. Método para agentes:
`skills/omniflux-kit/SKILL.md`.
