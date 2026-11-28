# Docker sample project (tests only)

A tiny Django app in docker compose for Untitled 3000's Docker support tests: `web` (Django
`runserver`), `worker` (a long-running process), the code bind-mounted at `/app`.
Automated tests use it with the fake docker; the opt-in real-engine tests
(`U3K_TEST_DOCKER=1`) build it — copy it to a temp dir first, never run it in place.
