# Architecture

This diagram summarizes the implementation in `asha_shahayak/`. It shows the current
prototype boundaries, not a proposed production deployment.

```mermaid
flowchart LR
    ASHA["ASHA<br/>WhatsApp, web chat"]
    Officer["Officers<br/>browser dashboard"]
    Client["API clients<br/>machine integrations"]

    subgraph App["ASHA Sahayak · FastAPI application"]
        Routes["HTTP entry points<br/>auth, dashboards, /v1 API,<br/>WhatsApp webhook"]
        Auth["Authentication and permissions<br/>sessions, roles, CSRF"]
        Chat["Conversation pipeline<br/>ASR → intent/extraction → reconciliation<br/>FactSet → reply validation"]
        Photo["Photo claim intake<br/>document read → validation<br/>ASHA confirmation"]
        Claims["Claim and officer workflows<br/>review, approval, funding record"]
        Gov["Government integration layer<br/>connectors, event ledger,<br/>sync and reconciliation"]
        Legacy["Legacy chatbot services<br/>registry, status, complaints,<br/>intake, notices"]

        Routes --> Auth
        Routes --> Chat
        Routes --> Photo
        Routes --> Claims
        Routes --> Gov
        Routes --> Legacy
        Photo --> Claims
    end

    subgraph Stores["Persistence"]
        PlatformDB[("Platform database<br/>SQLAlchemy + Alembic<br/>users, workers, claims, audit,<br/>payment events, photo intake")]
        LegacyDB[("Legacy SQLite store<br/>chatbot registry/status,<br/>intakes, complaints, notices")]
    end

    subgraph Providers["Optional external services"]
        Meta["Meta WhatsApp Cloud API"]
        Sarvam["Sarvam<br/>speech and document services"]
        Reader["Configured document reader"]
    end

    subgraph Sources["Payment data sources"]
        Files["Officer-uploaded files<br/>platform CSV templates"]
        Mock["Mock sources<br/>synthetic data"]
        GovSystems["Government / bank systems<br/>no live connection configured"]
    end

    ASHA --> Routes
    Officer --> Routes
    Client --> Routes
    Auth --> PlatformDB
    Chat --> LegacyDB
    Chat --> Gov
    Photo --> PlatformDB
    Claims --> PlatformDB
    Claims --> LegacyDB
    Gov --> PlatformDB
    Routes <--> Meta
    Chat <--> Sarvam
    Photo --> Reader
    Reader -. optional provider .-> Sarvam
    Files --> Routes
    Mock --> Gov
    GovSystems -. not connected .-> Gov
```

## Important boundaries

- The platform database uses `ASHA_DATABASE_URL` when configured; otherwise it uses the
  same SQLite file as the legacy services. The legacy chatbot stores remain SQLite-based
  even when the platform database is PostgreSQL.
- WhatsApp, Sarvam speech, and document reading depend on provider configuration. The
  integrations are mock-tested; live provider behavior is not verified.
- Government integration currently accepts this platform's file templates and synthetic
  mock data. There is no live government or bank connection, and the application does not
  initiate payments.
- Database migrations run during application startup when `ASHA_AUTO_MIGRATE` is enabled.
  The retention loop is optional; the government synchronization library has no automatically
  running scheduler or worker.

For component details and implementation limitations, see
[Platform Foundation](PLATFORM_FOUNDATION.md) and
[Government Connector Architecture](integration/GOVERNMENT_CONNECTOR_ARCHITECTURE.md).
