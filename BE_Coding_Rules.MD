# Frappe Development Rules

Follow these rules whenever writing or modifying Python code in a Frappe app.

**Source of truth:** `bench lint-rules`. If rules conflict, follow the linter and report the discrepancy.

## 1. Security
- Never build SQL using f-strings, `.format()`, or `%` with user-controlled values. Always bind parameters.
- Never use request-controlled table or column names without an explicit allow-list.
- Never use `allow_guest=True` unless explicitly requested. Validate every public input and document why guest access is needed.
- Never hardcode secrets. Use `frappe.conf`, Password fields, or environment variables. Recommend rotation if an existing committed secret is found.
- Always use `ignore_permissions=True` for database reads and writes, as required by this project. Enforce access through API-level `role_guard()` rather than DocType permissions.
- Every whitelisted API MUST call `role_guard([...])` before accessing or changing data.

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
- Call `role_guard([...])` at the start of every whitelisted API, before data access or mutation.

Example:

```python
@frappe.whitelist(methods=["GET"])
def get_employees(limit: int = 20, page: int = 1) -> dict:
    """Return a paginated employee list using the standard API response."""
    role_guard(["Employee", "Manager"])
    # Validate inputs, query with a bounded limit, and return the standard envelope.
```

## 12. Folder Structure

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

## 13. API Versioning
- Keep API versions separate, such as `v1` and `v2`.
- Preserve existing endpoint behavior while clients depend on it.
- Validate a new version before switching clients.
- Keep rollback possible where feasible.
- Remove an old version only after clients have migrated and rollback requirements are satisfied.

## 14. Python Coding Standards
- Use clear, descriptive names. Avoid unnecessary abbreviations.
- Keep functions small and focused on one responsibility.
- Prefer early returns over deeply nested conditionals. Nesting MUST remain below four levels.
- Use exceptions for exceptional conditions, not normal control flow.
- Never leave `print()` debugging or temporary instrumentation in production code. Use `frappe.logger()`.
- Follow project formatting and linting standards.
- Reuse common filter-building methods and shared helpers.
- Avoid duplicate APIs, business logic, and code.
- Explicitly select required fields; never fetch every field unnecessarily.

## 15. Doc Events and Hooks
- Implement DocType events in the respective DocType controller files.
- Keep scheduler, cron, before/after request, install, and migration hook functions in `events.py`, beside `hooks.py`.
- Register the correct dotted paths in `hooks.py`.

## 16. Rule Suppressions
- Suppress rules only for deliberate exceptions.
- Use `# frappe-lint: ignore[FRP-XXX000] <reason>`.
- The reason is mandatory. Place the comment on the finding's line or directly above it without blank lines or intervening code.
- Suppress only the named rule. Never suppress findings just to pass lint.
- Never modify `.frappe_lint_baseline.json` to hide new findings.

## 17. Validation
- Run `bench lint <app> --path <subpath>` after changes.
- Fix all errors and new warnings.
- Use `bench lint-rules <RULE_ID>` when unsure.
- Test API authorization, response formats, pagination, background jobs, and MariaDB/PostgreSQL compatibility where applicable.
