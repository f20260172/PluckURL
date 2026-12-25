# PluckURL — System Design Document

## 1. Overview & Goals
PluckURL is a production-minded URL shortener and custom QR platform built with Django, PostgreSQL, and Redis (with LocMemCache fallback). It is optimized for read-heavy redirect traffic while enforcing strict uniqueness, concurrency safety, abuse protection, and observability.

## 2. Short-Code Generation & Multi-Instance Uniqueness
- **Current Implementation**:
  - Auto-generated codes use a 7-character Base62 token (`secrets.choice`), yielding $62^7 \approx 3.52 \times 10^{12}$ combinations.
  - Custom aliases are validated (minimum 5 characters, `[A-Za-z0-9_-]`, reserved-word blocklist) and persisted inside `transaction.atomic()`.
  - Uniqueness is enforced at the database layer via a `UNIQUE` index on `ShortLink.short_code`. Under concurrent competing requests, `IntegrityError` is caught cleanly and returns `409 Conflict` for custom aliases or retries with a fresh Base62 token for auto-generated codes.
- **Multi-Instance Scaling**:
  - Because uniqueness is enforced by the shared PostgreSQL unique constraint (or a centralized ID range allocator / Snowflake / Redis `INCR` counter encoded in Base62), multiple stateless Django/Gunicorn instances behind a load balancer can generate codes concurrently without coordination locks or collisions.

## 3. Concurrent Writes & Click Tracking
- **Atomic Counters**: Redirects update `ShortLink.click_count` using Django `F("click_count") + 1` in a single SQL `UPDATE` statement, preventing lost updates under concurrent load.
- **Click Caps**: When `max_clicks` is set, the update includes `WHERE click_count < max_clicks` in SQL. If `0` rows are updated, the link has hit its cap, the cache entry is invalidated, and the user receives `404`.
- **Larger Deployment Evolution**: At very high redirect QPS (>10k req/s), synchronous `ClickEvent` inserts per redirect become a write bottleneck. In a larger deployment, click events would be buffered in Redis Streams / Kafka and batch-inserted by asynchronous workers (Celery/consumers), while `click_count` is periodically flushed from Redis counters to PostgreSQL.

## 4. Caching, Invalidation & Database Bottlenecks
- **Read-Through Cache**: Redirects (`GET /<short_code>`) check Redis (`pluck:link:<short_code>`) first (`X-Cache: HIT`), avoiding a primary DB `SELECT` on hot links.
- **Invalidation**: Any mutation (`PATCH` destination/expiry/cap/archive, `DELETE`, click-cap exhaustion, or 3+ abuse reports auto-quarantine) immediately calls `cache.delete(key)`. Time-based `expires_at` is stored in the cached payload and checked in-memory before redirecting.
- **Database Bottlenecks**:
  - Primary bottlenecks at scale are `ClickEvent` table growth and index bloat on `short_code` + `created_at`.
  - Mitigations: read replicas for analytics queries, time-based partitioning on `ClickEvent`, and connection pooling (PgBouncer).

## 5. Deployment Architecture & Scaling Beyond a Single Instance
- **Single-Instance (Docker / EC2 / Vercel)**:
  - Runs Gunicorn + WhiteNoise + PostgreSQL + Redis (or managed Postgres + Redis on Vercel/cloud).
  - Limitation: A single EC2 instance is a single point of failure and vertically bounded.
- **Multi-Instance Architecture**:
  - Place stateless Django containers behind an AWS Application Load Balancer (ALB) with `/api/health/` health checks.
  - Externalize state to Amazon RDS (PostgreSQL with Multi-AZ + read replicas) and Amazon ElastiCache (Redis).
  - Store secrets in AWS SSM Parameter Store / Secrets Manager.

## 6. Trade-offs & Future Improvements
- **Trade-offs**: Synchronous `ClickEvent` writes prioritize immediate analytics accuracy over raw redirect throughput; fixed-window rate limiting in Redis is simple and fast but allows brief boundary bursts compared to a sliding-window log.
- **Future Improvements**: Async click-event ingestion queue, Google Safe Browsing API integration, custom domain CNAME verification, and user accounts with OAuth.
