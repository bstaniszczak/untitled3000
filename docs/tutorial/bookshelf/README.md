# Bookshelf

A small Django app that lists books with their authors and prices. It is the sample project
of the [Untitled 3000](https://github.com/mstaniszczak/untitled3000) tutorial.

| Part | Where |
|---|---|
| Models: `Author`, `Book` | `books/models.py` |
| Prices with VAT | `books/pricing.py` |
| Pages: the list and one book | `books/views.py`, `books/templates/books/` |
| Tests (pytest) | `tests/` |

## How a request flows

```mermaid
flowchart LR
    browser([Browser]) --> urls[config/urls.py]
    urls --> views[books/views.py]
    views --> models[books/models.py]
    views --> pricing[books/pricing.py]
    views --> templates[books/templates]
    models --> db[(SQLite or PostgreSQL)]
```

## Running it

Locally, with SQLite:

```
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt      (Linux / macOS: .venv/bin/pip)
.venv\Scripts\python manage.py migrate
.venv\Scripts\python manage.py runserver
```

In docker compose, with PostgreSQL: `docker compose up -d`, then
`docker compose exec web python manage.py migrate`. The page is at
<http://127.0.0.1:8000/>.

Tests: `pytest` (in the virtual environment or in the `web` container).

- [x] List the books in stock
- [x] A page for each book
- [ ] Search by author
