# ADR-001: El kit de integración de Anexa — propiedad, paquetes, consumo y stack

- Estado: Aceptado (2026-12-01).
- Contexto: plan del hub de integraciones aprobado por el dueño el 2026-12-01.

## Contexto

Omnipax y OmniTrax escribieron por separado su cliente de Dynamics, su outbox, su SecretBox y su configuración de
Logfire, casi iguales. El hub central (Omniflux) necesita esas mismas piezas, y el agente local también. El dueño
quiere que lo genérico sea propiedad de Anexa Digital y no se ceda al cliente.

## Decisión

1. **Un repo privado `anexa-digital/omniflux-kit`, workspace de uv, una sola etiqueta `vX.Y.Z`** para cuatro
   distribuciones: `omniflux-kit` (`packages/kit`), `omniflux-dynamics` (`packages/dynamics`), `omniflux`
   (`packages/omniflux`, motor del hub) y `omniflux-agent` (`packages/agent`). Sobre, motor y protocolo del agente
   cambian juntos: un commit y una etiqueta, no cuatro repos.
2. **Lo genérico va primero al kit y vuelve como etiqueta**; nunca se copia código del kit en un consumidor. Los
   repos de cliente (`omniflux-<cliente>`) guardan solo lo específico: flujos, nombres de entidades propias,
   mapeos, homologaciones, despliegue. Los productos guardan su dominio y los contratos de sus eventos.
3. **Consumo por etiqueta de Git** con uv (`tag` + `subdirectory`) y `uv.lock`; cada consumidor sube de versión con
   `scripts/use-kit.sh vX.Y.Z`, que falla si el commit fijado no es el de la etiqueta.
4. **Propiedad**: `LICENSE` propietaria de Anexa Digital (repositorio privado), `authors = Anexa Digital`, cabecera
   de derechos de autor en cada archivo de código, verificada por una prueba. El cliente recibe el servicio y el
   instalador firmado del agente, nunca acceso al repo.
5. **Frontera de vocabulario**: el código del kit no nombra clientes, productos ni entidades propias de un cliente.
   Una prueba busca esos nombres y falla si aparecen.
6. **Stack único** en el kit, el hub, el agente y los repos de cliente:
   - **Python 3.14** solamente (`requires-python = ">=3.14"`); uv instala 3.14 también en la máquina del agente.
   - **uv** para todo: workspace, `uv.lock`, `uv sync --locked`, `uv run` para lint, tipos y pruebas, `uv build`.
     Sin pip, poetry ni archivos de requisitos sueltos.
   - **FastAPI** para la API del hub.
   - **httpx2** (`pydantic/httpx2`, `import httpx2`) es el único cliente HTTP. Nunca `httpx`, `requests` ni
     `aiohttp`. Las pruebas usan `httpx2.MockTransport` y los stubs del kit, no `respx` ni `pytest-httpx` (solo
     soportan httpx). Toda llamada pasa por `omniflux_kit.http.HttpClient`, así un cambio de API de httpx2 se corrige
     en un solo lugar.
   - **Pydantic v2** para todo lo que cruza un borde (sobres, contratos, cuerpos de la API, cuerpos hacia los
     destinos, resultados del agente, configuración con `pydantic-settings`), con `extra="forbid"`.
   - **Logfire** como única observabilidad, compacta y por niveles (ADR-002).
   - SQLAlchemy async + asyncpg + Alembic; pgmq 1.10.

## Consecuencias

- Omnipax y OmniTrax instalan `omniflux-kit` y `omniflux-dynamics` y borran sus copias en el corte de cada fase.
  Mientras tanto conviven `httpx` (su código propio) y `httpx2` (el kit): son paquetes distintos.
- Instalar una dependencia privada exige credencial al construir imágenes (secreto de BuildKit); se prueba en 0b.
- Un segundo cliente es lo que dirá qué más se promueve al kit; mientras tanto el motor tiene solo tres puntos de
  extensión (registro de flujos, lista de entidades, tipos de conexión).
