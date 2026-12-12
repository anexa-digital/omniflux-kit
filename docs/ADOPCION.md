# Adoptar el kit en un sistema

## Instalar

En el `pyproject.toml` del sistema:

```toml
[project]
dependencies = ["omniflux-kit[sql]", "omniflux-dynamics"]

[tool.uv.sources]
omniflux-kit = { git = "https://github.com/anexa-digital/omniflux-kit", tag = "v0.1.0", subdirectory = "packages/kit" }
omniflux-dynamics = { git = "https://github.com/anexa-digital/omniflux-kit", tag = "v0.1.0", subdirectory = "packages/dynamics" }
```

Copiar `scripts/use-kit.sh` de este repo al sistema y subir de versión siempre con él (`scripts/use-kit.sh vX.Y.Z`):
reescribe la etiqueta, actualiza `uv.lock`, falla si el commit fijado no es el de la etiqueta y sincroniza.

El repo es público: `uv` lo lee sin credencial. Solo necesita el CLI `git`, que la imagen `uv` slim no trae; en un
`Dockerfile` se instala en la etapa de dependencias, antes de `uv sync`:

```dockerfile
RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*
```

El CI de GitHub y `docker compose build` no necesitan nada más.

## Qué reemplaza

| En el sistema | Del kit |
|---|---|
| Cliente propio de Dynamics | `omniflux_dynamics.DynamicsClient` (`Connection` toma `client_secret` como `SecretStr`) |
| `SecretBox` propio | `omniflux_kit.secret_box.SecretBox(master_key, info=b"<el info que ya usa>")` |
| Cola pgmq propia | `omniflux_kit.pgmq` (el nombre de la cola es texto validado) |
| Verificación de webhooks propia | `omniflux_kit.webhooks.verify` |
| Outbox propio | `OutboxMixin` + `outbox_table_args` + `OutboxStore`, y `Relay` cuando el sistema entregue al hub |

Probado el 2026-12-01 sobre `staging` de ambos sistemas: instalar el kit no cambia la versión de ninguna dependencia que
ya tenían (agrega `omniflux-kit`, `omniflux-dynamics` y, donde no estaba, httpx2) y sus suites pasan igual.

El reemplazo se hace en el corte de cada fase, no al instalar: instalar la etiqueta no cambia el comportamiento.
Una excepción en las pruebas: con httpx2 instalado, el `TestClient` de Starlette (1.x) lo usa en vez de httpx. Las
cookies se comportan distinto: `client.cookies.set(nombre, valor)` sin dominio deja la cookie que puso el servidor
al lado y gana esa. Para presentar otra cookie, `client.cookies.clear()` antes (OmniTrax, ADR cloud-024).

## Observabilidad

Un proceso que use el kit llama una vez a `observability.configure(ObservabilitySettings(), service_name=...)` y a
`observability.instrument(app=..., engine=...)`. El nivel por defecto es `business`. Mientras un sistema conserve su
propia configuración de Logfire, no llama a `configure` del kit: sus spans de llamada siguen saliendo según su
propio muestreo.
