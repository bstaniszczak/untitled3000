# Compose files in a separate folder (tests only)

`deploy/` stands for a deployment repository that holds the compose file (and an env file)
for code that lives in a sibling folder: the tests copy `tests/fixtures/docker_sample` to
`shop/` next to `deploy/` and open `shop/` as the project with

```jsonc
{"docker": {"compose_files": ["../deploy/docker-compose.yml"], "service": "web"}}
```

The bind mount `../shop:/app` (relative to the compose file's folder) is what maps the
editor's files to the container. Copy both folders to a temp dir first; never run it in
place.
