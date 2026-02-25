# BI Properties – Microservices Media Access & Smart Sync System

## Architecture Overview

```
┌─────────────────────────────────────────────────────────────────────┐
│                          CLIENT DEVICES                              │
│          (Browser / Mobile App / Sales Tablet)                       │
└─────────────────────────┬───────────────────────────────────────────┘
                           │  HTTPS
                           ▼
┌─────────────────────────────────────────────────────────────────────┐
│                       API GATEWAY  :8000                             │
│   • JWT pre-validation (local)                                       │
│   • Rate limiting (Redis sliding window, 60 req/min per user)        │
│   • Route to upstream services                                       │
│   • Security headers                                                 │
└──┬──────────┬──────────┬─────────────┬───────────────────────────────┘
   │          │          │             │
   ▼          ▼          ▼             ▼
┌──────┐ ┌───────┐ ┌─────────┐ ┌──────────────┐
│ Auth │ │ Media │ │  Sync   │ │ Notification │
│ :8001│ │ :8002 │ │  :8003  │ │    :8004     │
└──┬───┘ └───┬───┘ └────┬────┘ └──────┬───────┘
   │         │           │             │
   └────┬────┘           │    ┌────────┘
        │                │    │
        ▼                ▼    ▼
   ┌─────────┐      ┌──────────┐
   │PostgreSQL│     │  Redis   │
   │(per-svc  │     │ Pub/Sub  │
   │ schema)  │     │  Cache   │
   └─────────┘      └──────────┘
                         │
                    ┌────▼─────┐
                    │  MinIO   │
                    │(S3-compat│
                    │ storage) │
                    └──────────┘
```

### Service Communication

| Pattern | Used For |
|---------|----------|
| **REST (synchronous)** | API Gateway → downstream services; Media Service → Auth Service (permission checks) |
| **Redis Pub/Sub (async event-driven)** | Media Service → Sync & Notification (upload events); Sync Service → Notification (sync events) |

**Why this hybrid approach?**
- Synchronous REST for operations where the caller needs an immediate response (auth verification, permission checks).
- Async pub/sub for side-effects (notifications, sync triggers) where coupling would increase latency unnecessarily. Redis is lightweight and already in the stack as a cache/rate-limiter.

---

## Services

### 1. API Gateway (`api-gateway/`)
Single entry point. Performs fast local JWT validation before forwarding.
Does **not** proxy media bytes – downloads are served via presigned MinIO URLs.

**Endpoints exposed:**
```
POST /api/auth/register
POST /api/auth/login
POST /api/auth/logout
GET  /api/auth/me
POST /api/auth/assign-villa     (ADMIN only)

POST /api/media/upload
GET  /api/media/villa/{villa_id}
GET  /api/media/{asset_id}/download
GET  /api/media/{asset_id}/versions
GET  /api/media/access-logs

POST /api/sync/trigger
GET  /api/sync/jobs/{user_id}

GET  /api/notifications/{user_id}
PATCH /api/notifications/{id}/read

GET  /health
```

---

### 2. Auth & RBAC Service (`auth-service/`)
Issues and validates JWTs. Enforces role-based access.

**Roles:**
| Role | Villa Access | Upload | View Logs |
|------|-------------|--------|-----------|
| `CLIENT` | Assigned villas only | ✗ | ✗ |
| `SALES_AGENT` | All villas | ✓ | ✓ |
| `ADMIN` | All villas | ✓ | ✓ |

JWT payload carries `role` and `assigned_villas[]` – downstream services can do fast in-memory checks for common cases, and call `/auth/check-permission` for authoritative checks.

Token revocation via Redis blacklist (logout invalidates token immediately, TTL = remaining JWT lifetime).

---

### 3. Media Service (`media-service/`)
Core service managing all media assets.

**Media Versioning:**
- Each upload creates a `MediaVersion` record with an auto-incremented `version_number`.
- Only one version is marked `is_current = true` at any time.
- Full history preserved – previous versions remain downloadable.

**Duplicate Prevention:**
- SHA-256 hash computed from file bytes **before** any DB write or storage upload.
- Hash stored in `media_versions.sha256_hash` with a `UNIQUE` constraint.
- If hash already exists → `409 Conflict` returned immediately with reference to existing version.
- Zero redundant bytes ever written to MinIO.

**Large File Support:**
- Files read as bytes via FastAPI's `UploadFile` (async streaming).
- Configurable `MAX_UPLOAD_SIZE_MB` (default 500 MB).
- Downloads served via **presigned MinIO URLs** (time-limited, e.g. 60 min) – media bytes bypass the service entirely, preventing memory bottlenecks.

**Access Logging:**
- Every `UPLOAD`, `DOWNLOAD`, `VIEW`, `DELETE` action writes an immutable `AccessLog` row.
- Logs include: `user_id`, `role`, `villa_id`, `ip_address`, `user_agent`, `timestamp`.
- Indexed on `(user_id, timestamp)` and `(villa_id, timestamp)` for fast queries.

---

### 4. Sync Service (`sync-service/`)
Simulates WiFi-triggered synchronisation.

**Flow:**
1. Client device connects to WiFi → `POST /api/sync/trigger`
2. Client sends its **local manifest** `{ asset_id: { version, sha256 } }`
3. Service fetches server-side manifest from Media Service
4. **Delta computation**: compares version numbers → returns only new/changed assets
5. Client downloads only the delta using presigned URLs from Media Service
6. `SyncJob` record tracks status, counts, and timing

**Duplicate download prevention:** Client never re-downloads files whose version number is already up-to-date locally.

---

### 5. Notification Service (`notification-service/`)
Event-driven. Subscribes to Redis channels in a background thread.

| Event | Notification |
|-------|-------------|
| `media.uploaded` | Broadcast to all agents: "New file uploaded to Villa X" |
| `sync.completed` | Personal to user: "Sync complete – N new files" |

REST API allows clients to poll their notification feed.

---

## Quick Start

### Prerequisites
- Docker 24+ and Docker Compose v2
- 4 GB RAM minimum

### Setup

```bash
# 1. Clone the repository
git clone https://github.com/sarbdeol/bi-media-system
cd bi-media-system

# 2. Configure environment
cp .env.example .env
# Edit .env to set strong passwords and JWT_SECRET

# 3. Start all services
docker-compose up --build -d

# 4. Verify all services are healthy
curl http://localhost:8000/health
```

### First-time usage

```bash
# Register an admin user
curl -X POST http://localhost:8000/api/auth/register \
  -H "Content-Type: application/json" \
  -d '{"email":"admin@biprops.com","full_name":"Admin","password":"secure123","role":"ADMIN"}'

# Login
curl -X POST http://localhost:8000/api/auth/login \
  -H "Content-Type: application/json" \
  -d '{"email":"admin@biprops.com","password":"secure123"}'
# → copy the access_token

# Register a client user
curl -X POST http://localhost:8000/api/auth/register \
  -H "Content-Type: application/json" \
  -d '{"email":"client@example.com","full_name":"John Client","password":"client123","role":"CLIENT"}'

# Assign villa to client (as admin)
curl -X POST http://localhost:8000/api/auth/assign-villa \
  -H "Authorization: Bearer <ADMIN_TOKEN>" \
  -H "Content-Type: application/json" \
  -d '{"user_id":"<CLIENT_USER_ID>","villa_id":"villa-001"}'

# Upload media (as sales agent)
curl -X POST http://localhost:8000/api/media/upload \
  -H "Authorization: Bearer <AGENT_TOKEN>" \
  -F "villa_id=villa-001" \
  -F "name=Exterior Front View" \
  -F "media_type=IMAGE" \
  -F "file=@/path/to/photo.jpg"

# Download media
curl -X GET "http://localhost:8000/api/media/<ASSET_ID>/download" \
  -H "Authorization: Bearer <CLIENT_TOKEN>"
# → returns presigned URL valid for 60 minutes

# Trigger WiFi sync (client device)
curl -X POST http://localhost:8000/api/sync/trigger \
  -H "Authorization: Bearer <CLIENT_TOKEN>" \
  -H "Content-Type: application/json" \
  -d '{"villa_id":"villa-001","trigger_type":"WIFI","local_manifest":{}}'
```

### MinIO Console
Access at `http://localhost:9001` (credentials in `.env`).

---

## Security Model

### Authentication
- **JWT (RS256-ready, currently HS256)** with 60-minute expiry.
- Tokens are stateless but can be revoked instantly via Redis blacklist.
- Auth Service is the single source of truth for token validation.
- API Gateway does a fast local JWT decode to reject obviously invalid tokens early (before forwarding to Auth Service).

### Authorisation (RBAC)
- Role is embedded in JWT claims for fast reads.
- Authoritative permission check (including villa assignment lookup) is delegated to Auth Service via `/auth/check-permission`.
- CLIENT users cannot upload, delete, or view access logs.
- Villa assignment is a DB-level record – cannot be spoofed via JWT alone.

### Storage Security
- MinIO bucket has no public access (private policy applied on creation).
- Media is only accessible via **time-limited presigned URLs** (default 60 min, configurable).
- Storage keys are hierarchical: `villas/{villa_id}/assets/{asset_id}/v{n}/{filename}` – path traversal is not possible because keys are constructed server-side.

### Network Security
- Internal service-to-service communication is on the Docker private network (not exposed to the internet).
- API Gateway is the **only** externally exposed service.
- In production: internal endpoints (e.g., `/auth/verify-token`, `/auth/check-permission`) should be protected by network policy or a service mesh (e.g., Istio mTLS), not by auth headers.

### Input Validation
- All request bodies validated by Pydantic v2.
- File size enforced server-side (configurable cap).
- SHA-256 ensures content integrity.

---

## Scalability

### Horizontal Scaling
All services are **stateless** – scale any service by increasing replicas:

```yaml
# docker-compose (production: use Kubernetes)
media-service:
  deploy:
    replicas: 4
```

| Component | Scaling Strategy |
|-----------|-----------------|
| API Gateway | Multiple replicas behind a load balancer (e.g., AWS ALB, Nginx) |
| Auth Service | Stateless JWT – scale freely; Redis handles token revocation centrally |
| Media Service | Stateless – scale freely; MinIO handles concurrent writes |
| Sync Service | Stateless – scale freely |
| Notification Service | Multiple Redis pub/sub consumers work independently |
| PostgreSQL | Read replicas for reporting; connection pooling via PgBouncer |
| MinIO | Distributed mode across multiple nodes for petabyte-scale storage |
| Redis | Redis Cluster or AWS ElastiCache for HA |

### Database-per-Service Pattern
Each microservice owns its own PostgreSQL database schema, preventing tight coupling and enabling independent schema evolution.

### Large File Handling
- Files up to 500 MB supported (configurable).
- For files > 100 MB, a presigned **upload URL** pattern (upload directly to MinIO, bypassing the service) can be added to eliminate memory pressure on the Media Service.
- MinIO supports multipart upload for very large files natively.

---

## Project Structure

```
bi-media-system/
├── docker-compose.yml
├── .env.example
├── init-db.sql
├── README.md
│
├── api-gateway/
│   ├── Dockerfile
│   ├── requirements.txt
│   └── app/
│       ├── main.py         # Gateway logic, rate limiting, routing
│       └── config.py
│
├── auth-service/
│   ├── Dockerfile
│   ├── requirements.txt
│   └── app/
│       ├── main.py         # Auth endpoints, RBAC
│       ├── models.py       # User, VillaAssignment
│       ├── schemas.py      # Pydantic models
│       ├── crud.py         # DB operations
│       ├── auth.py         # JWT + password utils
│       ├── config.py
│       └── database.py
│
├── media-service/
│   ├── Dockerfile
│   ├── requirements.txt
│   └── app/
│       ├── main.py         # Upload, download, versioning, logging
│       ├── models.py       # MediaAsset, MediaVersion, AccessLog
│       ├── storage.py      # MinIO abstraction
│       ├── config.py
│       └── database.py
│
├── sync-service/
│   ├── Dockerfile
│   ├── requirements.txt
│   └── app/
│       ├── main.py         # WiFi sync, delta computation
│       └── models.py       # SyncJob
│
└── notification-service/
    ├── Dockerfile
    ├── requirements.txt
    └── app/
        └── main.py         # Redis subscriber + REST API
```

---

## Tech Stack

| Layer | Technology | Reason |
|-------|-----------|--------|
| API Framework | FastAPI | Async, high performance, OpenAPI docs auto-generated |
| ORM | SQLAlchemy 2.0 | Mature, type-safe, migration support (Alembic) |
| Database | PostgreSQL 15 | ACID compliance, JSON support, excellent indexing |
| Cache / Pub-Sub | Redis 7 | Rate limiting, token blacklist, event bus |
| Object Storage | MinIO (S3-compatible) | Self-hosted S3, drop-in replace with AWS S3 in production |
| Auth | JWT (python-jose) + bcrypt | Industry standard, stateless, revocable |
| Container | Docker + Docker Compose | Reproducible, production-ready |

---

## API Documentation

Interactive Swagger UI available per service (when running):
- API Gateway: http://localhost:8000/docs
- Auth: http://localhost:8001/docs
- Media: http://localhost:8002/docs
- Sync: http://localhost:8003/docs
- Notifications: http://localhost:8004/docs

---

## Assumptions & Design Decisions

1. **Event-driven for notifications** – chosen over webhook polling to decouple notification delivery from the upload flow. The system remains responsive even if the Notification Service is temporarily down (Redis persists the message).

2. **Presigned URLs for downloads** – media bytes never flow through application services. This eliminates a significant potential bottleneck and simplifies the services.

3. **SHA-256 for deduplication** – collision probability is negligible (2⁻²⁵⁶). Checked at the DB level with a UNIQUE constraint as the final guard, even if application logic is bypassed.

4. **Database-per-service** – each service has total ownership of its data. No cross-service JOINs. Services communicate via APIs, not shared tables.

5. **Sync is pull-based** – clients initiate sync when WiFi is available, which is the correct pattern for media-heavy mobile/tablet apps to avoid unexpected cellular data usage.
