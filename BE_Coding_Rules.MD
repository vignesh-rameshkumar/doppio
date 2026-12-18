# Frappe Development Rules

Follow these rules whenever writing or modifying Python code in a Frappe app.

**Source of truth:** `bench lint-rules`. If rules conflict, follow the linter and report the discrepancy.

## 1. Security
- Never build SQL using f-strings, `.format()`, or `%` with user-controlled values. Always bind parameters.
- Never use request-controlled table or column names without an explicit allow-list.
- Never use `allow_guest=True` unless explicitly requested. Validate every public input and document why guest access is needed.
- Never hardcode secrets. Use `frappe.conf`, Password fields, or environment variables. Recommend rotation if an existing committed secret is found.
- Always use `ignore_permissions=True` for database reads and writes, as required by this project. Enforce access through API-level `role_guard()` rather than DocType permissions.
- Every **custom** whitelisted API (one not built as an API Engine config) MUST call `role_guard([...])`, or — when the endpoint also needs rate limiting — be decorated with `core.utils.secure_rate_limit(roles=[...], ...)`, before accessing or changing data. Use one or the other, not both.
- **Never** wrap an API Engine config's handler (`core.api_engine.get_handler.get_data` / `core.api_engine.post_handler.post_data`) with `role_guard` or `secure_rate_limit`. Configs already enforce `roles` / `dept` on every call, and POST configs already have built-in `rate_limit` / `dedupe_window` ([section 16](#16-config-rules-get_configs--post_configs)); layering either guard on top is redundant and, for `secure_rate_limit`, meaningless (it would rate-limit the shared `get_data`/`post_data` endpoint itself, not your config key).

## 2. Schema
- Never guess DocTypes, fields, child tables, or hook paths. Verify them in the actual schema and source code.
- Every field used in queries, filters, ordering, and document operations must exist.

## 3. Database Compatibility
- Every raw SQL query MUST work on both MariaDB and PostgreSQL.
- Prefer Frappe Database APIs or Query Builder.
- Use raw SQL only when those APIs cannot satisfy the requirement portably.
- If database-specific SQL is unavoidable, explicitly handle both engines.
- Always bind SQL parameters.

## 4. List APIs and Pagination
- Every list API MUST enforce pagination and a database query limit.
- Defaults: `page = 1`, `limit = 20`, sort order = `modified DESC`.
- Maximum `limit = 100`. Clamp larger client values to `100`.
- Reject or correct zero and negative page/limit values.
- Calculate `pages = ceil(total / limit)` internally using the same filters as the data query. Return `0` pages when no records exist.
- Return `page`, `limit`, and `pages`. **Never expose `total` unless explicitly requested.**
- Apply a database-level limit and offset; do not fetch all records just to paginate them.

## 5. GET API Response
- Every GET API MUST use the same response envelope:

```json
{
  "message": {
    "status": "success",
    "status_code": 200,
    "message": "Data retrieved successfully",
    "data": [],
    "pagination": {
      "page": 1,
      "limit": 20,
      "total": 95,
      "pages": 5
    }
  }
}
```

- List APIs: `data` MUST be an array and include `pagination`.
- Single-record APIs: `data` MUST be an object. Omit `pagination` only when it does not apply.
- Keep response keys, types, and nesting consistent.
- Include `total` only when explicitly requested.
- Use meaningful messages and the actual HTTP status code.

## 6. Performance and Background Jobs
- Never query inside loops, comprehensions, or generators. Avoid N+1 queries.
- Fetch records in bulk and use dictionaries or sets for lookups.
- Read multiple fields with one `frappe.db.get_value()` call.
- Never use `frappe.get_doc()` just to read fields.
- Always bound or paginate `frappe.get_all()` and `frappe.get_list()` queries.
- Never use `fields=["*"]`. Select only required fields.
- Long-running operations and import/export APIs MUST run as background jobs. Return a job ID or status so clients can track progress.

## 7. Network
- Every `requests` or `Session` request MUST specify `timeout=`.

## 8. Transactions
- Never call `frappe.db.commit()` inside a whitelisted API. Frappe manages the request transaction.
- Never commit inside loops, except deliberate checkpoints in long-running jobs with a comment explaining why.

## 9. Cache
- Every `frappe.cache().set_value()` call MUST specify `expires_in_sec`, or have explicit invalidation when the underlying data changes.
- Store four or more related keys sharing a dynamic prefix as one dictionary under one key with one TTL.

## 10. Error Handling
- Never use bare `except:`.
- Never silently suppress exceptions.
- Avoid broad `except Exception` unless intentionally handled, logged, and justified.

## 11. API Standards
- Every `@frappe.whitelist()` MUST declare `methods=["GET"]` or `methods=["POST"]`.
- GET = read-only. POST = state changes.
- Annotate every whitelisted function parameter. `*args` and `**kwargs` are exempt.
- New public and backend functions SHOULD include parameter and return type annotations.
- Python annotations do not replace runtime validation.
- Document each API's purpose, parameters, expected payload, and response with a docstring or nearby comments.
- Call `role_guard([...])` at the start of every **custom** whitelisted API, before data access or mutation — or decorate it with `core.utils.secure_rate_limit(roles=[...], calls=..., period=..., ...)` when it also needs rate limiting (it checks roles/dept itself, so `role_guard` is then redundant). This does not apply to API Engine configs; see [section 1](#1-security) and [section 14](#14-api-engine-usage-core).

Example:

```python
@frappe.whitelist(methods=["GET"])
def get_employees(limit: int = 20, page: int = 1) -> dict:
    """Return a paginated employee list using the standard API response."""
    role_guard(["Employee", "Manager"])
    # Validate inputs, query with a bounded limit, and return the standard envelope.
```

## 12. Non-Whitelisted Function Naming
- Prefix a function with a single underscore (`_`) when it is **not** decorated with `@frappe.whitelist()` and must never be called directly as an API, e.g. `def _calculate_leave_balance(employee: str) -> float:`.
- The prefix signals intent: this is an internal helper, not a public endpoint, even to someone who has not read its decorators.
- Do not prefix a function that is genuinely meant to become whitelisted later; only use it for deliberately private helpers (used from controllers, other helpers, or background jobs).

## 13. Field-Level Business Validation
- Enforce field-level and state-transition validation inside the owning DocType's controller (`validate()`, `before_save()`, or another doc event method), per [section 20](#20-doc-events-and-hooks), driven by the app's actual business rules — never a generic or assumed rule.
- Typical cases that need this: who may change a field and from/to which values (e.g. an Employee may move their own Leave Request from `Pending` to `Cancelled` only if they hold no Approver role), and scope-of-authority checks (e.g. a Department Lead may approve only requests belonging to their own department, never another department's).
- **Never assume an unstated business rule.** When the allowed transitions, roles, or ownership scope for a DocType are not already documented or clearly evident from existing code, confirm them with the user before writing the validation. Do not invent a transition matrix or an approval scope.
- This validation is additional to, not a replacement for, the `role_guard([...])` check at the API boundary ([section 1](#1-security)) and any RBAC `static` filter scoping on API Engine configs ([section 14](#14-api-engine-usage-core)). `role_guard` and `static` filters gate *whether the caller may call the endpoint / see the record at all*; this validation gates *whether this specific transition, on this specific document, is allowed for this specific caller*.

## 14. API Engine Usage (Core)
Reference: `apps/core/GET_API.md` and `apps/core/POST_API.md` (API Engine v2.1.0, `core/api_engine`).
- For a new read endpoint (list or single record) or a straightforward create/update endpoint, prefer a configuration-driven endpoint — a `GET_CONFIGS` / `POST_CONFIGS` entry in `<app>/config/*.py` — over writing a bespoke `@frappe.whitelist()` function. The engine gives whitelisted fields, filters, pagination, and response envelope for free, with no endpoint code.
- Write a custom whitelisted API only when the API Engine genuinely cannot express the requirement (submit/cancel/delete, multi-document transactions, complex cross-doctype logic, or a permission scope that needs more than `roles`/`dept`). Note briefly, in the API's docstring, why a config was not used.
- **Static filters are the RBAC boundary, never optional/mandatory ones.** A field that scopes access — department, owner, project, company, and the like — belongs only in `filters.static` (or a related parent's `filters.static`). Never put an access-scoping field in `filters.optional` / `filters.mandatory`: those come from the request, so the caller would control their own scope.
- Prefer a dotted function path for a dynamic scope value (resolved via `frappe.get_attr` at request time), e.g. `"department": "myapp.utils.current_user_department"`, over a hardcoded constant, so the static filter always reflects the authenticated caller, not a fixed value.
- On POST configs, remember `filters.static` is a **lookup-only** condition — it is never written to a newly created document ([POST_API.md §7](../core/POST_API.md)). Pair every RBAC-scoping static filter with a matching `resolvers` entry so a new document is stamped with the same scope value it was looked up by; otherwise a user can create a document outside their own scope even though they cannot read or update someone else's.
- A config's `roles` / `dept` check is the engine's *only* access control — it does not consult Frappe's document permissions, user permissions, or field-level permlevels ([GET_API.md §4](../core/GET_API.md), [POST_API.md §4](../core/POST_API.md)). Keep `fields` minimal and keep `static` filters tight.
- **RBAC and rate limiting are already built into every config** — `roles` / `dept` on every GET and POST config, plus `rate_limit` / `dedupe_window` on every POST config. Do not call `role_guard()` or decorate anything with `core.utils.secure_rate_limit` for a config; those two are for **custom** whitelisted APIs only ([section 1](#1-security), [section 11](#11-api-standards)). GET configs are not rate-limited by the engine at all ([GET_API.md §21](../core/GET_API.md)); if a specific GET config truly needs rate limiting, that is itself a sign to write a custom API instead.
- A config's `fields` list is a static whitelist validated once when the config loads ([section 16](#16-config-rules-get_configs--post_configs)) — it cannot be made conditional on the caller's role (e.g. `"fields": [...] if frappe.get_roles() ... else [...]` at module level only runs once per worker, not per request, and silently serves the wrong field set to every other caller on that worker). To vary the field set by role, define **separate config keys** per field tier with non-overlapping `roles` (e.g. `"doctype_a_basic"` vs `"doctype_a_full"`), or, if one single endpoint must trim fields per caller, that is a case for a custom whitelisted API instead.

## 15. Avoid Duplicate Data-Fetch APIs
- Before writing a new API (an API Engine config or a custom whitelisted function) to read data from a DocType, check whether an existing API already returns the same or overlapping data — search `<app>/config/*.py` for existing `GET_CONFIGS` keys, and use `core.api_engine.get_handler.get_config_info` / `get_validation_errors` to inspect configs already registered in `core`.
- If an existing API returns the same shape, reuse it or extend it (an extra optional field, alias, or filter) instead of creating a parallel one.
- **Never add a new data-fetching API on your own judgment.** Ask the user whether an existing API already serves the need first, even when you are not fully sure — confirm, don't assume.

## 16. Config Rules (GET_CONFIGS / POST_CONFIGS)
Enforced in CI by `bench lint-rules FRP-CFG010`–`FRP-CFG023`; run `bench lint-rules <RULE_ID>` for a rule's exact meaning.
- Define configs only in `<app>/config/*.py` (a filename starting with `__` is skipped), as a plain `GET_CONFIGS` and/or `POST_CONFIGS` dict, grouped by domain to match the folder structure in [section 17](#17-folder-structure).
- Config keys are **global across every installed app**; pick a unique, descriptive key (e.g. `"<app>_<domain>_<purpose>"`) — a duplicate key silently loses to whichever module loaded first.
- Every field named anywhere in a config (`fields`, `filters.*`, `search_fields`, `sort_by` / `order_by`, `date_field`, `alias` keys, `related_parents[].fields`, `child_tables[].fields`) must exist on the real DocType. Verify it in the schema; never guess (ties to [section 2](#2-schema)).
- `roles` is mandatory and must be a non-empty list. Add `dept` only when department-based access is an explicit, confirmed requirement, not a default.
- A config that fails validation is silently skipped by the engine (`Configuration key '<key>' not found`) — this is a production bug, not an access control. After adding or changing a config, call `get_validation_errors?key=<key>` to confirm it loaded, then `bench restart` so every worker picks it up. Configs auto-reload per request only under `developer_mode`, which must stay off outside local development.
- On POST configs, set `allow_create` / `allow_update` / `allow_rename` explicitly whenever a config should not support one of them (e.g. a status-update endpoint should set `allow_create: False`, so a typo in `name` cannot silently create a new document instead of updating the intended one).
- Use `resolvers` for every server-set value (owner, company, workflow defaults, RBAC scope fields per [section 14](#14-api-engine-usage-core)) instead of trusting the caller's payload for the same field.
- Keep `rate_limit` and `dedupe_window` deliberate for endpoints called frequently or by retry-prone clients, rather than leaving the defaults (`60`/min, `5`s) unexamined.
- Document each config's purpose and access scope with a short comment above it, same as a custom whitelisted API ([section 11](#11-api-standards)).

## 17. Folder Structure

Follow Frappe's standard app structure. Organize custom APIs by version and domain.

```text
food/food/
├── docs/
│   └── bookings.MD
├── helpers/
├── food/
│   └── food_requests/
│       └── food_requests.py
├── v1/
│   ├── __init__.py
│   ├── bookings/
│   ├── consumption/
│   ├── inventory/
│   ├── reports/
│   ├── dashboard/
│   └── tests/
├── v2/
│   ├── __init__.py
│   ├── bookings/
│   ├── consumption/
│   ├── inventory/
│   ├── reports/
│   ├── dashboard/
│   └── tests/
├── hooks.py
└── events.py
```

- `v1/` and `v2/`: versioned whitelisted APIs grouped by domain.
- `__init__.py`: expose intended endpoint imports where required.
- `helpers/`: shared helper functions.
- DocType controller files: DocType-specific business logic and document events.
- `hooks.py`: register scheduler, install, migrate, request, and other hooks.
- `events.py`: implement non-DocType hook functions.
- `docs/`: API documentation and examples.
- `tests/`: API tests organized by version where appropriate.
- Verify every hook path and import.

## 18. API Versioning
- Keep API versions separate, such as `v1` and `v2`.
- Preserve existing endpoint behavior while clients depend on it.
- Validate a new version before switching clients.
- Keep rollback possible where feasible.
- Remove an old version only after clients have migrated and rollback requirements are satisfied.

## 19. Python Coding Standards
- Use clear, descriptive names. Avoid unnecessary abbreviations.
- Keep functions small and focused on one responsibility.
- Prefer early returns over deeply nested conditionals. Nesting MUST remain below four levels.
- Use exceptions for exceptional conditions, not normal control flow.
- Never leave `print()` debugging or temporary instrumentation in production code. Use `frappe.logger()`.
- Follow project formatting and linting standards.
- Reuse common filter-building methods and shared helpers.
- Avoid duplicate APIs, business logic, and code.
- Explicitly select required fields; never fetch every field unnecessarily.

## 20. Doc Events and Hooks
- Implement DocType events in the respective DocType controller files.
- Keep scheduler, cron, before/after request, install, and migration hook functions in `events.py`, beside `hooks.py`.
- Register the correct dotted paths in `hooks.py`.

## 21. Rule Suppressions
- Suppress rules only for deliberate exceptions.
- Use `# frappe-lint: ignore[FRP-XXX000] <reason>`.
- The reason is mandatory. Place the comment on the finding's line or directly above it without blank lines or intervening code.
- Suppress only the named rule. Never suppress findings just to pass lint.
- Never modify `.frappe_lint_baseline.json` to hide new findings.

## 22. Validation
- Run `bench lint <app> --path <subpath>` after changes.
- Fix all errors and new warnings.
- Use `bench lint-rules <RULE_ID>` when unsure.
- Test API authorization, response formats, pagination, background jobs, and MariaDB/PostgreSQL compatibility where applicable.
