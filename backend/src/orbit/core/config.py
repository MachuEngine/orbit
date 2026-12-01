"""환경 변수 기반 설정. 접두는 `ORBIT_`이다.

비밀 값(DB URL의 비밀번호 포함)에는 기본값을 두지 않는다.
- `ORBIT_DATABASE_URL`: 앱 런타임용. `orbit_app` 역할(소유자 아님, NOBYPASSRLS)로 접속한다.
- `ORBIT_MIGRATION_DATABASE_URL`: 마이그레이션용. `orbit_owner` 역할로 접속한다.
  앱 프로세스에는 설정하지 않는다.
- `ORBIT_ENV`: `dev`일 때만 개발용 로그인(`POST /api/dev/login`)이 열린다. 기본값은 `prod`이고,
  `prod`에서는 Google 로그인 설정이 모두 있어야 API 앱이 시작된다(ADR-0016 §1).
- Google 로그인(ADR-0016): `ORBIT_GOOGLE_CLIENT_ID`, `ORBIT_GOOGLE_CLIENT_SECRET`,
  `ORBIT_GOOGLE_REDIRECT_URI`(콜백 절대 주소), `ORBIT_SESSION_SIGNING_KEY`(또는
  `ORBIT_SESSION_SIGNING_KEY_FILE`, 32바이트 이상), `ORBIT_LOGIN_ALLOWED_EMAILS`(쉼표 구분,
  비어 있으면 아무도 로그인하지 못한다). Google 엔드포인트(`ORBIT_GOOGLE_AUTH_URL`,
  `ORBIT_GOOGLE_TOKEN_URL`, `ORBIT_GOOGLE_JWKS_URL`)는 https만 허용하고 기본값은 Google 운영 주소다.
- 계정 연결(ADR-0016 §2·§3): `ORBIT_GOOGLE_CONNECT_REDIRECT_URI`(연결 콜백 절대 주소, 없으면 로그인
  주소의 `/api/auth/google/callback`을 `/api/connections/google/callback`으로 바꾼 값),
  `ORBIT_DATA_KEY_FILE`(KEK 파일, 있으면 시작 때 읽는다), `ORBIT_CONNECTOR_MODE`(`sim`|`google`,
  기본 sim. google이면 연결 설정이 모두 있어야 시작한다), `ORBIT_GOOGLE_REVOKE_URL`.
- `ORBIT_DEV_WORKSPACE_ID`: 개발용 로그인이 세션을 발급할 워크스페이스. 없으면 로그인은 404다.
- `ORBIT_SESSION_TTL_SECONDS`: 쿠키 세션 유효 시간. 기본 12시간.
- `ORBIT_SIM_SNAPSHOT_PATH`, `ORBIT_SIM_ACCOUNT_ID`: 개발용 Sim 커넥터가 읽을 합성 스냅샷과 계정.
- `ORBIT_USER_TIMEZONE`: 비서가 상대 날짜를 계산할 때 쓰는 IANA 시간대.
- 메일 색인(ADR-0019): `ORBIT_EMBEDDING_PROVIDER`(`openai`|`fake`, 기본 openai. fake는 테스트·Sim용
  결정적 임베더), `ORBIT_EMBEDDING_MODEL_ID`(기본 `text-embedding-3-small`, 1536차원이어야 한다),
  `ORBIT_MAIL_INDEX_SYNC_INTERVAL_SECONDS`(주기 동기화 기준, 기본 15분),
  `ORBIT_MAIL_INDEX_QUERY_STALE_SECONDS`(질의 직전 동기화 기준, 기본 5분),
  `ORBIT_MAIL_INDEX_QUERY_SYNC_TIMEOUT_SECONDS`(질의 직전 동기화 시간 상한, 기본 10초).
  OpenAI 임베더의 키와 주소는 `LLMSettings`의 `ORBIT_OPENAI_API_KEY`·`ORBIT_OPENAI_BASE_URL`을 쓴다.
- 음성 입력(ADR-0025): `ORBIT_STT_PROVIDER`(`openai`|`fake`, 기본 openai. fake는 테스트·Sim용 결정적
  구현), `ORBIT_STT_MODEL_ID`(기본 `gpt-transcribe`. 빈 값·`latest` 별칭이면 시작 시 실패),
  `ORBIT_VOICE_MAX_TRANSCRIBES_PER_HOUR`(워크스페이스당 시간당 전사 횟수, 기본 60),
  `ORBIT_VOICE_MAX_SECONDS_PER_DAY`(워크스페이스당 24시간 총 녹음 시간 초, 기본 1800).
  OpenAI 구현의 키와 주소는 `LLMSettings`의 `ORBIT_OPENAI_API_KEY`·`ORBIT_OPENAI_BASE_URL`을 쓴다.
- 실행 한도(ADR-0044): `ORBIT_RUN_MAX_PER_HOUR`(워크스페이스당 최근 1시간 run 수, 기본 30),
  `ORBIT_RUN_MAX_COST_USD_PER_DAY`(최근 24시간 run 비용 합 USD, 기본 1.0). 추정 기본값이며 측정값이
  아니다. `ORBIT_RUN_MAX_ACTIVE`(대기·실행 중 run 수, 기본 2, 승인 대기 제외).
- G3 인젝션 경고(ADR-0033): `ORBIT_INJECTION_GUARD`(`off`|`jev`, 기본 off). jev면 읽은 메일·문서
  본문을 Jev(`AI_GATEWAY_API_KEY`)로 판정해 의심이면 경고한다. 키가 없으면 워커가 시작하지 않는다.
- 운영 배포(ADR-0022): `ORBIT_EMBEDDED_WORKER`(기본 false, true면 API 프로세스 안에서 작업 워커를
  함께 돌린다), `ORBIT_STATIC_DIR`(빌드한 프론트 디렉터리. 있으면 `/api` 밖의 경로를 서빙한다).
"""

import uuid
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from orbit.llm.stt import DEFAULT_STT_MODEL_ID, validate_stt_model_id
from orbit.voice.limits import DEFAULT_MAX_SECONDS_PER_DAY, DEFAULT_MAX_TRANSCRIBES_PER_HOUR


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="ORBIT_", extra="ignore")

    database_url: SecretStr
    migration_database_url: SecretStr | None = None
    env: Literal["dev", "prod"] = "prod"
    dev_workspace_id: uuid.UUID | None = None
    session_ttl_seconds: float = Field(default=43200.0, gt=0)
    llm_model_id: str | None = None  # 설정 지문용. 비어 있으면 지문에 "unset"으로 들어간다
    sim_snapshot_path: str | None = None
    sim_account_id: str = "acct-alice"
    user_timezone: str = "Asia/Seoul"
    approval_ttl_seconds: float = Field(default=900.0, gt=0)  # D5-5 후보값 15분
    sse_poll_interval_seconds: float = Field(default=0.25, gt=0)
    sse_session_recheck_seconds: float = Field(default=2.0, ge=0)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"  # ORBIT_LOG_LEVEL

    # Google 로그인 (ADR-0016 §1)
    google_client_id: str | None = None
    google_client_secret: SecretStr | None = None
    google_redirect_uri: str | None = None
    session_signing_key: SecretStr | None = None
    session_signing_key_file: str | None = None
    login_allowed_emails: Annotated[list[str], NoDecode] = Field(default_factory=list)
    google_auth_url: str = "https://accounts.google.com/o/oauth2/v2/auth"
    google_token_url: str = "https://oauth2.googleapis.com/token"  # noqa: S105 (주소이지 비밀이 아니다)
    google_jwks_url: str = "https://www.googleapis.com/oauth2/v3/certs"
    google_revoke_url: str = "https://oauth2.googleapis.com/revoke"

    # 계정 연결 (ADR-0016 §2·§3)
    google_connect_redirect_uri: str | None = None
    data_key_file: str | None = None
    connector_mode: Literal["sim", "google"] = "sim"

    # 메일 색인 (ADR-0019 §4·§6)
    embedding_provider: Literal["openai", "openrouter", "fake"] = "openai"
    embedding_model_id: str = Field(default="text-embedding-3-small", min_length=1)
    mail_index_sync_interval_seconds: float = Field(default=900.0, gt=0)
    mail_index_query_stale_seconds: float = Field(default=300.0, ge=0)
    mail_index_query_sync_timeout_seconds: float = Field(default=10.0, gt=0)

    # G3 인젝션 경고(ADR-0033). jev면 Jev 판정기를 켠다. 키가 없으면 워커가 시작하지 않는다
    injection_guard: Literal["off", "jev"] = "off"

    # 음성 입력 (ADR-0025)
    stt_provider: Literal["openai", "openrouter", "fake"] = "openai"
    stt_model_id: str = DEFAULT_STT_MODEL_ID
    voice_max_transcribes_per_hour: int = Field(default=DEFAULT_MAX_TRANSCRIBES_PER_HOUR, gt=0)
    voice_max_seconds_per_day: float = Field(default=DEFAULT_MAX_SECONDS_PER_DAY, gt=0)

    # run 한도 (ADR-0044 §1). 기본값은 개인 사용 기준의 보수적 추정이다
    run_max_per_hour: int = Field(default=30, gt=0)
    run_max_cost_usd_per_day: float = Field(default=1.0, gt=0)
    run_max_active: int = Field(default=2, gt=0)  # 끝나지 않은 run 수(승인 대기 제외)

    @field_validator("stt_model_id")
    @classmethod
    def _fixed_stt_model_id(cls, value: str) -> str:
        return validate_stt_model_id(value)  # 빈 값·별칭이면 ValueError라 시작이 실패한다

    @model_validator(mode="after")
    def _openrouter_model_ids_are_prefixed(self) -> "Settings":
        # OpenRouter 모델 ID는 `제공자/모델` 형식이다(ADR-0043). 접두사 없는 기본값을 막는다.
        if self.embedding_provider == "openrouter" and "/" not in self.embedding_model_id:
            raise ValueError("embedding provider가 openrouter이면 모델 ID에 '/'가 있어야 한다")
        if self.stt_provider == "openrouter" and "/" not in self.stt_model_id:
            raise ValueError("stt provider가 openrouter이면 모델 ID에 '/'가 있어야 한다")
        return self

    # 운영 배포 (ADR-0022)
    embedded_worker: bool = False  # true면 API 프로세스가 작업 워커를 같은 이벤트 루프에서 돌린다
    static_dir: str | None = None  # 있으면 /api 밖의 경로에 이 디렉터리(빌드한 프론트)를 서빙한다

    @field_validator("log_level", mode="before")
    @classmethod
    def _upper_log_level(cls, value: object) -> object:
        return value.strip().upper() if isinstance(value, str) else value

    @field_validator(
        "google_client_id",
        "google_client_secret",
        "google_redirect_uri",
        "session_signing_key",
        "session_signing_key_file",
        "google_connect_redirect_uri",
        "data_key_file",
        "static_dir",
        mode="before",
    )
    @classmethod
    def _blank_login_setting_is_unset(cls, value: object) -> object:
        # `.env`에서 `KEY=`처럼 비워 둔 값은 설정하지 않은 것으로 본다.
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("login_allowed_emails", mode="before")
    @classmethod
    def _split_allowed_emails(cls, value: object) -> object:
        if isinstance(value, str):
            return [part.strip().lower() for part in value.split(",") if part.strip()]
        if isinstance(value, list):
            return [str(part).strip().lower() for part in value if str(part).strip()]
        return value

    @field_validator("google_auth_url", "google_token_url", "google_jwks_url", "google_revoke_url")
    @classmethod
    def _require_https_endpoint(cls, value: str) -> str:
        if not value.startswith("https://"):
            raise ValueError("Google 엔드포인트 주소는 https://만 허용한다")
        return value

    def signing_key(self) -> bytes | None:
        """쿠키 서명 키. 환경 변수 값을 먼저 쓰고, 없으면 파일에서 읽는다. 없으면 None."""
        if self.session_signing_key is not None:
            return self.session_signing_key.get_secret_value().encode("utf-8")
        if self.session_signing_key_file is not None:
            try:
                content = Path(self.session_signing_key_file).read_text(encoding="utf-8").strip()
            except OSError as exc:
                raise RuntimeError(
                    "ORBIT_SESSION_SIGNING_KEY_FILE을 읽을 수 없다 (파일 경로와 권한 확인)"
                ) from exc
            return content.encode("utf-8") if content else None
        return None

    def connect_redirect_uri(self) -> str | None:
        """연결 콜백 주소. 따로 정하지 않았으면 로그인 콜백 주소에서 유도한다."""
        if self.google_connect_redirect_uri:
            return self.google_connect_redirect_uri
        login = self.google_redirect_uri
        suffix = "/api/auth/google/callback"
        if login and login.endswith(suffix):
            return login[: -len(suffix)] + "/api/connections/google/callback"
        return None

    def missing_connection_settings(self) -> list[str]:
        """계정 연결에 빠진 설정의 환경 변수 이름. 비어 있으면 연결 흐름을 열 수 있다."""
        missing: list[str] = []
        if not self.google_client_id:
            missing.append("ORBIT_GOOGLE_CLIENT_ID")
        if self.google_client_secret is None:
            missing.append("ORBIT_GOOGLE_CLIENT_SECRET")
        if not self.connect_redirect_uri():
            missing.append("ORBIT_GOOGLE_CONNECT_REDIRECT_URI")
        key = self.signing_key()
        if key is None or len(key) < 32:
            missing.append("ORBIT_SESSION_SIGNING_KEY")
        if not self.data_key_file:
            missing.append("ORBIT_DATA_KEY_FILE")
        return missing

    def missing_google_login_settings(self) -> list[str]:
        """Google 로그인에 빠진 설정의 환경 변수 이름. 비어 있으면 로그인을 열 수 있다."""
        missing: list[str] = []
        if not self.google_client_id:
            missing.append("ORBIT_GOOGLE_CLIENT_ID")
        if self.google_client_secret is None:
            missing.append("ORBIT_GOOGLE_CLIENT_SECRET")
        if not self.google_redirect_uri:
            missing.append("ORBIT_GOOGLE_REDIRECT_URI")
        elif self.env != "dev" and not self.google_redirect_uri.startswith("https://"):
            missing.append("ORBIT_GOOGLE_REDIRECT_URI(https 주소여야 한다)")
        key = self.signing_key()
        if key is None:
            missing.append("ORBIT_SESSION_SIGNING_KEY")
        elif len(key) < 32:
            missing.append("ORBIT_SESSION_SIGNING_KEY(32바이트 이상이어야 한다)")
        if not self.login_allowed_emails:
            missing.append("ORBIT_LOGIN_ALLOWED_EMAILS")
        return missing


def get_settings() -> Settings:
    """환경 변수에서 설정을 읽는다. 필수 값이 없으면 ValidationError가 난다."""
    return Settings()


class LLMSettings(BaseSettings):
    """LLM 호출 설정. DB·API 경로가 이 설정 없이 동작하도록 `Settings`와 분리했다.

    - `ORBIT_LLM_MODEL_ID`: 고정 모델 ID (D9-3). 형식 검증은 `orbit.llm.model_id`가 한다.
    - `ORBIT_LLM_PROVIDER_ORDER`: 쉼표로 구분한 제공자 우선순위 (D9-4).
    - `ORBIT_LLM_ACCEPTED_RESPONSE_MODEL_IDS`: 쉼표 구분. 요청 ID와 다르지만 같은 모델로
      인정할 응답 모델 ID 목록. 기본은 빈 값.
    - `ORBIT_OPENROUTER_API_KEY`: 기본값 없음, 빈 값 거절. provider가 openrouter일 때만 필수.
    - `ORBIT_LLM_PROVIDER`: `openrouter`(기본) | `openai`(ADR-0014, 파일럿용 임시).
      openai이면 `ORBIT_OPENAI_API_KEY`가 필수이고 `ORBIT_LLM_PROVIDER_ORDER`는 쓰지 않는다.
    - `ORBIT_OPENAI_BASE_URL`: 기본 `https://api.openai.com/v1`, https만 허용.
    - `ORBIT_LLM_REASONING_EFFORT`: openai 추론 강도(none|minimal|low|medium|high|xhigh).
      비우면 보내지 않는다.
    - `ORBIT_LLM_SEND_TEMPERATURE`: 기본 거짓. 거짓이면 openai 어댑터는 temperature를 보내지 않고
      그 사실을 설정 지문에 남긴다(추론 모델은 temperature를 지원하지 않을 수 있다).
    - `ORBIT_LLM_PRICE_INPUT_PER_MTOK`, `..._CACHED_INPUT_PER_MTOK`, `..._OUTPUT_PER_MTOK`,
      `ORBIT_LLM_PRICE_SOURCE`: 1백만 토큰당 달러 단가표(openai 비용 계산용). 하나라도 있으면
      네 값이 모두 있어야 한다. 없으면 비용은 None(미상)이다.
    """

    model_config = SettingsConfigDict(env_prefix="ORBIT_", extra="ignore")

    llm_model_id: str
    llm_provider: Literal["openrouter", "openai"] = "openrouter"
    llm_provider_order: Annotated[list[str], NoDecode] = Field(default_factory=list)
    openrouter_api_key: SecretStr | None = None
    openai_api_key: SecretStr | None = None
    openai_base_url: str = "https://api.openai.com/v1"
    llm_reasoning_effort: Literal["none", "minimal", "low", "medium", "high", "xhigh"] | None = None
    llm_send_temperature: bool = False
    llm_price_input_per_mtok: float | None = Field(default=None, ge=0)
    llm_price_cached_input_per_mtok: float | None = Field(default=None, ge=0)
    llm_price_output_per_mtok: float | None = Field(default=None, ge=0)
    llm_price_source: str | None = None
    llm_accepted_response_model_ids: Annotated[list[str], NoDecode] = Field(default_factory=list)
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    llm_timeout_seconds: float = Field(default=60.0, gt=0)
    llm_max_retries: int = Field(default=2, ge=0)

    # API 키 빈 값 거절은 선택한 provider의 키에만 건다(`_provider_requirements`).
    # 쓰지 않는 provider의 키가 `.env`에 빈 값으로 남아 있어도 시작을 막지 않는다.

    @field_validator(
        "llm_reasoning_effort", "llm_price_source", "openrouter_api_key", mode="before"
    )
    @classmethod
    def _blank_is_unset(cls, value: object) -> object:
        # `.env`에서 `KEY=`처럼 비워 둔 값은 설정하지 않은 것으로 본다.
        if isinstance(value, SecretStr):
            value = value.get_secret_value()
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator(
        "llm_price_input_per_mtok",
        "llm_price_cached_input_per_mtok",
        "llm_price_output_per_mtok",
        mode="before",
    )
    @classmethod
    def _blank_price_is_unset(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("openrouter_base_url", "openai_base_url")
    @classmethod
    def _require_https(cls, value: str) -> str:
        if not value.startswith("https://"):
            raise ValueError("base URL은 https://만 허용한다")
        return value

    @model_validator(mode="after")
    def _provider_requirements(self) -> "LLMSettings":
        key = self.openrouter_api_key if self.llm_provider == "openrouter" else self.openai_api_key
        if key is not None and not key.get_secret_value().strip():
            raise ValueError("API 키가 비어 있다")
        if self.llm_provider == "openrouter":
            if self.llm_reasoning_effort == "minimal":
                raise ValueError("OpenRouter는 추론 강도 minimal을 지원하지 않는다")
            if self.openrouter_api_key is None:
                raise ValueError("provider가 openrouter이면 ORBIT_OPENROUTER_API_KEY가 필요하다")
            if not self.llm_provider_order:
                raise ValueError("provider가 openrouter이면 ORBIT_LLM_PROVIDER_ORDER가 필요하다")
        elif self.openai_api_key is None:
            raise ValueError("provider가 openai이면 ORBIT_OPENAI_API_KEY가 필요하다")
        prices = (
            self.llm_price_input_per_mtok,
            self.llm_price_cached_input_per_mtok,
            self.llm_price_output_per_mtok,
        )
        if any(p is not None for p in prices) and (
            any(p is None for p in prices) or not self.llm_price_source
        ):
            raise ValueError("단가표는 입력·캐시 입력·출력 단가와 출처가 모두 있어야 한다")
        return self

    @field_validator("llm_accepted_response_model_ids", mode="before")
    @classmethod
    def _split_accepted_ids(cls, value: object) -> object:
        if isinstance(value, str):
            return [part.strip() for part in value.split(",") if part.strip()]
        return value

    @field_validator("llm_provider_order", mode="before")
    @classmethod
    def _split_provider_order(cls, value: object) -> object:
        if isinstance(value, str):
            value = [part.strip() for part in value.split(",") if part.strip()]
        return value


def get_llm_settings() -> LLMSettings:
    """환경 변수에서 LLM 설정을 읽는다. 필수 값이 없으면 ValidationError가 난다."""
    return LLMSettings()


class OpenAIAccess(BaseSettings):
    """OpenAI·OpenRouter 키·주소만 읽는다. 모델 ID가 필요 없는 호출(STT)이 `LLMSettings` 없이
    쓰려는 것이다.

    환경 변수는 `LLMSettings`와 같다(`ORBIT_OPENAI_API_KEY`, `ORBIT_OPENAI_BASE_URL`,
    `ORBIT_OPENROUTER_API_KEY`, `ORBIT_OPENROUTER_BASE_URL`).
    """

    model_config = SettingsConfigDict(env_prefix="ORBIT_", extra="ignore")

    openai_api_key: SecretStr | None = None
    openai_base_url: str = "https://api.openai.com/v1"
    openrouter_api_key: SecretStr | None = None
    openrouter_base_url: str = "https://openrouter.ai/api/v1"

    @field_validator("openai_api_key", "openrouter_api_key", mode="before")
    @classmethod
    def _blank_key_is_unset(cls, value: object) -> object:
        if isinstance(value, SecretStr):
            value = value.get_secret_value()
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("openai_base_url", "openrouter_base_url")
    @classmethod
    def _require_https(cls, value: str) -> str:
        if not value.startswith("https://"):
            raise ValueError("base URL은 https://만 허용한다")
        return value
