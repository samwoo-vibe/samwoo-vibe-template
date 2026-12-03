import importlib.util
import os
import re
import shlex
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def load_handoff_exporter():
    path = ROOT / "scripts/export_handoff.py"
    spec = importlib.util.spec_from_file_location("react_handoff_exporter", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_nginx_preserves_api_proxy_contract() -> None:
    nginx = read("frontend/nginx.conf")

    assert "location ~ ^/api(?:/|$)" in nginx
    assert "proxy_pass http://backend:8000;" in nginx
    assert "proxy_pass http://backend:8000/;" not in nginx
    # backend가 공개 주소(https://<앱 주소>)를 그대로 보도록 Host와 원래 스킴을 넘긴다.
    assert "proxy_set_header Host $http_host;" in nginx
    assert "proxy_set_header X-Forwarded-Proto $public_scheme;" in nginx
    assert "proxy_set_header X-Forwarded-For $remote_addr;" in nginx
    assert "$proxy_add_x_forwarded_for" not in nginx
    assert "default $scheme;" in nginx
    assert "https   https;" in nginx


def test_nginx_supports_bounded_uploads_and_websockets() -> None:
    nginx = read("frontend/nginx.conf")

    assert "client_max_body_size 50m;" in nginx
    assert "proxy_set_header Upgrade $http_upgrade;" in nginx
    assert "proxy_set_header Connection $connection_upgrade;" in nginx
    assert "proxy_read_timeout 3600s;" in nginx
    assert "proxy_send_timeout 3600s;" in nginx


def test_nginx_prevents_stale_spa_shells_without_disabling_asset_cache() -> None:
    nginx = read("frontend/nginx.conf")

    assert '"/index.html"    "no-cache, no-store, must-revalidate";' in nginx
    assert '~^/api(?:/|$)    "no-store";' in nginx
    assert '~^/assets/       "public, max-age=31536000, immutable";' in nginx
    assert "add_header Cache-Control $cache_control always;" in nginx


def test_nginx_allows_only_self_and_company_messenger_frames() -> None:
    nginx = read("frontend/nginx.conf")
    policy = (
        "frame-ancestors 'self' https://play-on.samwooeleco.com "
        "https://mattermost-wpjh.srv1808091.hstgr.cloud"
    )

    assert "x-frame-options" not in nginx.lower()
    assert nginx.lower().count("content-security-policy") == 1
    assert f'add_header Content-Security-Policy "{policy}" always;' in nginx


def test_nginx_all_locations_inherit_server_headers() -> None:
    # A single add_header in any child block drops ALL inherited headers,
    # including CSP, cache policy and the other security headers.
    tokens = shlex.shlex(read("frontend/nginx.conf"), posix=True, punctuation_chars="{};")
    tokens.whitespace_split = True
    scopes: list[list[str]] = []
    directive: list[str] = []

    for token in tokens:
        if token == "{":
            scopes.append(directive)
            directive = []
        elif token == "}":
            scopes.pop()
        elif token == ";":
            if directive and directive[0] == "add_header":
                assert scopes == [["server"]], "Keep all add_header directives at server scope"
            directive = []
        else:
            directive.append(token)

    assert not scopes


def test_vite_matches_production_api_and_websocket_routing() -> None:
    vite = read("frontend/vite.config.ts")

    assert '"^/api(?:/|$)"' in vite
    assert "rewrite:" not in vite
    assert "changeOrigin: false" in vite
    assert "ws: true" in vite


def test_compose_fails_closed_and_hides_database_from_frontend() -> None:
    compose = read("compose.yaml")

    assert 'DATABASE_URL: "__NOT_AVAILABLE_IN_FRONTEND__"' in compose
    assert "${COOLIFY_RESOURCE_UUID:?COOLIFY_RESOURCE_UUID must be provided by Coolify}" in compose
    # Coolify 4.5 빌드: 런타임 값은 빈 기본값으로 두고 앱이 빈 값을 거부한다.
    assert compose.count("${APP_BASE_URL:-}") == 2
    assert "DATABASE_URL: ${DATABASE_URL:-}" in compose
    assert "${DATABASE_URL:?" not in compose and "${APP_BASE_URL:?" not in compose


FRONTEND_SENTINEL = "__NOT_AVAILABLE_IN_FRONTEND__"
# The provisioner (app/manifest.py) treats every other environment key as a custom secret.
PROVISIONER_STANDARD_KEYS = {"DATABASE_URL", "APP_BASE_URL", "APP_ENV", "ALLOWED_LOGIN_IDS"}


def compose_environments(compose: str) -> dict[str, dict[str, str]]:
    """`environment` mappings per service, for this repository's two-space compose layout."""
    environments: dict[str, dict[str, str]] = {}
    in_services = False
    service = None
    in_environment = False
    for line in compose.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent == 0:
            in_services = stripped == "services:"
            service, in_environment = None, False
        elif in_services and indent == 2 and stripped.endswith(":"):
            service, in_environment = stripped[:-1], False
            environments[service] = {}
        elif service and indent == 4:
            in_environment = stripped == "environment:"
        elif service and in_environment and indent == 6 and ":" in stripped:
            key, value = stripped.split(":", 1)
            environments[service][key.strip()] = value.strip().strip('"')
    return environments


def custom_secret_violations(compose: str) -> list[str]:
    """What the provisioner would reject: an unmasked custom key in frontend or a non-runtime form in backend."""
    environments = compose_environments(compose)
    custom = {key for env in environments.values() for key in env} - PROVISIONER_STANDARD_KEYS
    problems = []
    for key in sorted(custom):
        if environments.get("frontend", {}).get(key) != FRONTEND_SENTINEL:
            problems.append(f'frontend must set {key}: "{FRONTEND_SENTINEL}"')
        backend_value = environments.get("backend", {}).get(key)
        if backend_value is not None and not (
            backend_value == f"${{{key}:-}}" or backend_value.startswith(f"${{{key}:?")
        ):
            problems.append(f"backend must read {key} as ${{{key}:-}}")
    return problems


def test_every_custom_environment_key_is_masked_in_frontend() -> None:
    assert custom_secret_violations(read("compose.yaml")) == []


def test_custom_key_check_catches_unmasked_non_secret_settings() -> None:
    compose = """services:
  frontend:
    environment:
      DATABASE_URL: "__NOT_AVAILABLE_IN_FRONTEND__"
      AI_API_KEY: "__NOT_AVAILABLE_IN_FRONTEND__"
      APP_BASE_URL: ${APP_BASE_URL:-}
  backend:
    environment:
      DATABASE_URL: ${DATABASE_URL:-}
      APP_BASE_URL: ${APP_BASE_URL:-}
      APP_ENV: ${APP_ENV:-dev}
      AI_API_KEY: ${AI_API_KEY:-}
      AI_MODEL: ${AI_MODEL:-gpt-small}
"""
    assert custom_secret_violations(compose) == [
        'frontend must set AI_MODEL: "__NOT_AVAILABLE_IN_FRONTEND__"',
        "backend must read AI_MODEL as ${AI_MODEL:-}",
    ]


def test_frontend_uses_a_supported_unprivileged_nginx_release() -> None:
    dockerfile = read("frontend/Dockerfile")
    manifest = read("samwoo-service.yaml")
    nginx = read("frontend/nginx.conf")

    assert "FROM nginxinc/nginx-unprivileged:1.30.4-alpine" in dockerfile
    assert "EXPOSE 8080" in dockerfile
    assert "public_port: 8080" in manifest
    assert "listen 8080;" in nginx


def test_container_images_are_pinned_by_digest() -> None:
    backend = read("backend/Dockerfile")
    frontend = read("frontend/Dockerfile")

    assert backend.count("@sha256:") == 2
    assert frontend.count("@sha256:") == 2
    assert "COPY --from=ghcr.io/astral-sh/uv:0.11.32@sha256:" in backend


def test_docs_describe_public_route_without_shared_basic_auth() -> None:
    readme = read("README.md")
    agents = read("AGENTS.md")
    frontend = read("frontend/src/main.tsx")

    assert "배포 주소 자체에는" in readme
    assert "기본 공개" in agents
    assert "회사 공용 HTTP Basic Auth가 적용되지 않습니다" in readme
    assert "APP_BASE_URL" in agents
    assert "공개 방문자" in frontend
    assert "인증 미구현" in frontend
    assert "samwooax" not in frontend


def test_docs_make_deployment_handoff_optional_and_forbid_real_data() -> None:
    readme = read("README.md")
    agents = read("AGENTS.md")

    assert "배포하지 않을 때는 ZIP을 만들 필요가 없습니다" in readme
    assert "사용자가 배포 의사를 명확히 밝히기 전에는 인계 ZIP을 만들" in agents
    assert "배포 담당자에게 전달" in readme
    assert "실제 회사 데이터" in readme
    assert "실제 회사 데이터" in agents
    assert "Nextcloud" not in readme
    assert "Nextcloud" not in agents


def test_docs_require_default_imap_login_unless_another_auth_is_requested() -> None:
    readme = read("README.md")
    agents = read("AGENTS.md")

    for document in (readme, agents):
        assert "play.samwooeleco.com" in document
        assert "993" in document
        assert "IMAP" in document
        assert "별도" in document
        assert "비밀번호" in document
    assert "다른 인증 방식을 명시했다면" in agents
    assert "메일함" in agents
    assert "SMTP 연결도 만들지 않는다" in agents
    assert "rate limit" in agents
    assert "backend의 모든 보호" in agents


def test_docs_use_samwoo_ui_standard_by_default_unless_overridden() -> None:
    readme = read("README.md")
    agents = read("AGENTS.md")

    for document in (readme, agents):
        assert "samwoo-vibe/samwoo-ui-standard" in document
        assert "별도" in document
        assert "디자인" in document
        assert "Coolify 배포" in document
    assert "기본 UI 디자인 기준" in agents
    assert "사용자의 요청을 우선" in agents
    assert "실제 회사" in agents
    assert "합성 한국어 데이터를 사용" in agents
    assert "Vite proxy" in agents
    assert "갤러리용 예시 콘텐츠는 남아 있지 않음" in agents


def test_local_environment_defines_the_canonical_base_url() -> None:
    env_example = read(".env.example")

    assert "APP_BASE_URL=http://127.0.0.1:5173" in env_example


def test_compose_limits_cpu_for_every_service() -> None:
    compose = read("compose.yaml")

    assert compose.count('cpus: "1.0"') == 2
    assert compose.count("pids_limit: 256") == 2
    assert compose.count("- ALL") == 2
    assert compose.count("- no-new-privileges:true") == 2
    assert 'user: "101:101"' in compose
    assert 'user: "10001:10001"' in compose


def test_backend_bounds_concurrent_connections() -> None:
    dockerfile = read("backend/Dockerfile")

    assert "ENTRYPOINT []" in dockerfile
    assert "--limit-concurrency 100" in dockerfile


def test_backend_trusts_forwarded_scheme_from_frontend_proxy() -> None:
    dockerfile = read("backend/Dockerfile")

    # frontend Nginx 주소는 배포마다 바뀌므로 모든 peer를 믿고, Nginx가 전달 헤더를 덮어쓴다.
    assert "--proxy-headers" in dockerfile
    assert "--forwarded-allow-ips='*'" in dockerfile


def test_messenger_iframe_login_contract_is_documented_and_wired() -> None:
    readme = read("README.md")
    agents = read("AGENTS.md")
    main = read("backend/app/main.py")

    for document in (readme, agents):
        assert "HttpOnly; Secure; SameSite=None; Partitioned" in document
        assert "HttpOnly; SameSite=Lax" in document
        assert "backend/app/web_session.py" in document
        assert "set_session_cookie" in document
        assert "clear_session_cookie" in document
        assert "Sec-Fetch-Site: cross-site" in document
        assert "다른 사이트의 iframe" in document
    assert "적절한 `SameSite`" not in agents
    assert "로그인을 만들 때는 이 모듈을 쓴다" in agents
    assert "예전 비분할 쿠키를 같은 응답에서 함께 만료" in agents
    assert "메신저 origin은 허용하지 않는다" in agents
    assert "상태를 바꾸는 API를 GET으로 만들지" in agents
    assert (
        "app.add_middleware(SameOriginWriteMiddleware, app_origin=app.state.app_base_url)" in main
    )


DOWNLOAD_HELPER = "frontend/src/download.ts"
# 회사 메신저 PC 앱은 도구 창 안의 내려받기를 같은 주소로 다시 받는다. 직접 만든 `<a download>`
# (클릭 직후 blob 해제가 섞이기 쉽다)와 로그인이 필요한 `/api/` 파일로의 직접 이동은 그 앱에서만
# 실패하므로 download.ts 밖에서는 쓰지 않는다(AGENTS.md 「파일 내려받기」).
DOWNLOAD_VIOLATION_PATTERNS = {
    "직접 만든 <a download>": re.compile(
        r"\.download\s*=(?!=)|setAttribute\(\s*[\"']download[\"']|<a\b[^>]*?\sdownload\b"
    ),
    "/api/ 파일로 직접 이동": re.compile(
        r"\b(?:href|action)\s*=\s*\{?\s*[`\"']/api/"
        r"|window\.open\(\s*[`\"']/api/"
        r"|\blocation(?:\.href)?\s*=(?!=)\s*[`\"']/api/"
        r"|\blocation\.(?:assign|replace)\(\s*[`\"']/api/"
    ),
}


def download_violations(source: str) -> list[str]:
    problems = []
    for label, pattern in DOWNLOAD_VIOLATION_PATTERNS.items():
        for match in pattern.finditer(source):
            line = source.count("\n", 0, match.start()) + 1
            problems.append(f"{line}행 {label}")
    return problems


def test_frontend_downloads_go_through_download_helper() -> None:
    helper = read(DOWNLOAD_HELPER)
    assert "export async function downloadFile(" in helper
    assert "export function saveBlob(" in helper
    assert "export const OBJECT_URL_REVOKE_DELAY_MS = 5 * 60 * 1000;" in helper
    assert 'credentials: "include"' in helper

    problems = []
    for path in sorted((ROOT / "frontend/src").rglob("*")):
        relative = path.relative_to(ROOT).as_posix()
        if path.suffix in {".ts", ".tsx", ".js", ".jsx"} and relative != DOWNLOAD_HELPER:
            source = path.read_text(encoding="utf-8")
            problems += [f"{relative} {problem}" for problem in download_violations(source)]
    assert problems == [], "파일 내려받기는 frontend/src/download.ts의 downloadFile·saveBlob을 쓴다"


def test_download_check_catches_direct_links_and_hand_rolled_blobs() -> None:
    source = """
const a = document.createElement("a");
a.href = URL.createObjectURL(blob);
a.download = name;
a.click();
URL.revokeObjectURL(a.href);
link.setAttribute('download', name);
<a className="button" href={url} download>받기</a>
<a href="/api/reports/1/export">엑셀</a>
<a href={`/api/reports/${id}/export`}>엑셀</a>
window.location.href = `/api/export?month=${month}`;
window.open("/api/export");
<form action="/api/export" method="post" target="_blank">
if (link.download === name) {}
<img src={previewUrl} /> URL.revokeObjectURL(previewUrl);
"""
    assert download_violations(source) == [
        "4행 직접 만든 <a download>",
        "7행 직접 만든 <a download>",
        "8행 직접 만든 <a download>",
        "9행 /api/ 파일로 직접 이동",
        "10행 /api/ 파일로 직접 이동",
        "11행 /api/ 파일로 직접 이동",
        "12행 /api/ 파일로 직접 이동",
        "13행 /api/ 파일로 직접 이동",
    ]


def test_download_rule_is_documented() -> None:
    agents = read("AGENTS.md")

    assert "## 파일 내려받기" in agents
    assert "**파일 내려받기는 모두 `frontend/src/download.ts`를 거친다.**" in agents
    assert "`downloadFile(url, 기본파일명)`" in agents
    assert "`saveBlob(blob, 파일명)`" in agents
    assert "`click()` 직후에 해제(`URL.revokeObjectURL`)하지 않는다" in agents
    assert "`Content-Disposition: attachment`에 UTF-8 `filename*`" in agents
    assert "회사 메신저 PC 앱의 도구 창에서 로그인한 상태로 실제로 받아 열어 본다" in agents


def test_postgresql_pool_fits_the_provisioned_role_limit() -> None:
    database = read("backend/app/db.py")

    assert "pool_size=5" in database
    assert "max_overflow=3" in database
    assert "pool_timeout=5" in database
    assert 'connect_args={"connect_timeout": 5}' in database
    assert '"connect_timeout": 5' in read("backend/migrations/env.py")


def test_frontend_does_not_depend_on_external_fonts() -> None:
    styles = read("frontend/src/styles.css")
    nginx = read("frontend/nginx.conf")

    assert "fonts.googleapis.com" not in styles
    assert 'add_header X-Content-Type-Options "nosniff" always;' in nginx
    assert 'add_header Referrer-Policy "no-referrer" always;' in nginx
    assert (
        'add_header Permissions-Policy "camera=(), microphone=(), geolocation=()" always;' in nginx
    )


def test_handoff_rejects_environment_and_private_key_files(tmp_path: Path) -> None:
    exporter = load_handoff_exporter()

    assert exporter.excluded(Path(".env.production"))
    assert exporter.excluded(Path(".envrc"))
    assert exporter.excluded(Path("client-secret.txt"))
    assert exporter.excluded(Path("signing.key"))
    assert exporter.excluded(Path("id_ed25519"))
    assert exporter.excluded(Path(".ssh/id_ecdsa"))
    assert exporter.excluded(Path("config/secrets.toml"))
    assert exporter.excluded(Path("config/credentials.json"))
    assert exporter.excluded(Path(".aws/credentials"))
    assert exporter.excluded(Path("application_default_credentials.json"))
    assert exporter.excluded(Path("data/cache.sqlite-wal"))
    assert exporter.excluded(Path("data/cache.db-journal"))
    assert exporter.excluded(Path("backups/prod.db.bak"))
    assert exporter.excluded(Path("copies/cache.sqlite.copy"))
    assert exporter.excluded(Path("local-data/employees.xlsx"))
    assert exporter.excluded(Path("frontend/public/customers.csv"))
    assert exporter.excluded(Path("backend/app/export.parquet"))
    assert not exporter.excluded(Path(".env.example"))
    sensitive_file = tmp_path / "client-secret.txt"
    sensitive_file.touch()
    with pytest.raises(ValueError, match="비밀 가능성"):
        exporter.copy_tree(sensitive_file, tmp_path / "exported.txt")


def test_dockerignore_excludes_nested_credentials() -> None:
    for relative_name in ("backend/.dockerignore", "frontend/.dockerignore"):
        dockerignore = read(relative_name)
        for pattern in (
            "**/.git",
            "**/.env",
            "**/.env.*",
            ".env*",
            "**/.env*",
            "**/*.pem",
            "**/.npmrc",
            "**/.ssh",
            "**/id_ed25519",
            "**/secrets.*",
            "**/credentials.*",
            "*.db*",
            "**/*.db*",
            "*.sqlite*",
            "**/*.sqlite*",
        ):
            assert pattern in dockerignore

    gitignore = read(".gitignore")
    assert "secrets.*" in gitignore
    assert "credentials.*" in gitignore
    assert "id_ed25519" in gitignore
    assert ".ssh/" in gitignore
    assert "*.sqlite-*" in gitignore
    assert "*.db*" in gitignore
    assert "*.sqlite*" in gitignore


def test_handoff_rejects_recursive_project_output() -> None:
    exporter = load_handoff_exporter()

    with pytest.raises(ValueError, match="_handoff"):
        exporter.validate_output_dir(ROOT, ROOT / "frontend" / "src" / "export")


def test_backend_rejects_empty_database_url() -> None:
    import subprocess
    import sys

    result = subprocess.run(
        [sys.executable, "-c", "import app.db"],
        cwd=ROOT / "backend",
        env={**os.environ, "DATABASE_URL": "  "},
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode != 0
    assert "DATABASE_URL must be configured" in result.stderr
