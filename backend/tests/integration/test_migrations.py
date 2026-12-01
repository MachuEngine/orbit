"""마이그레이션 upgrade → downgrade → upgrade. 소유자 역할로 테스트 전용 DB에서 실행한다."""

from alembic import command
from sqlalchemy import create_engine, text

from integration.support import alembic_config, require_test_database


def _tables(owner_url: str) -> set[str]:
    engine = create_engine(owner_url)
    try:
        with engine.connect() as conn:
            rows = conn.execute(
                text(
                    "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
                    " AND (tablename IN ('workspace', 'conversation', 'message')"
                    " OR tablename LIKE 'procrastinate\\_%' ESCAPE '\\'"
                    " OR tablename IN ('run', 'run_event', 'run_message', 'tool_call',"
                    " 'approval', 'execution', 'checkpoints', 'checkpoint_blobs',"
                    " 'checkpoint_writes', 'checkpoint_migrations', 'auth_session',"
                    " 'app_user', 'membership', 'connection', 'index_scope',"
                    " 'sync_state', 'source_item', 'chunk', 'notification',"
                    " 'notification_setting', 'voice_usage', 'desktop_login_code',"
                    " 'desktop_connect_ticket',"
                    " 'desktop_connect_pending', 'mail_graph_entity', 'mail_graph_relation',"
                    " 'mail_graph_community', 'mail_graph_extraction', 'mail_graph_build'))"
                )
            )
            return {r[0] for r in rows}
    finally:
        engine.dispose()


def _procrastinate_leftovers(owner_url: str) -> int:
    """Procrastinate 함수·타입이 남았는지 센다(테이블은 `_tables`가 본다)."""
    engine = create_engine(owner_url)
    try:
        with engine.connect() as conn:
            return int(
                conn.execute(
                    text(
                        "SELECT (SELECT count(*) FROM pg_proc WHERE proname LIKE 'procrastinate%')"
                        " + (SELECT count(*) FROM pg_type WHERE typname LIKE 'procrastinate%'"
                        " AND typtype <> 'c')"
                    )
                ).scalar_one()
            )
    finally:
        engine.dispose()


def _app_can_read_alembic_version(owner_url: str) -> bool:
    engine = create_engine(owner_url)
    try:
        with engine.connect() as conn:
            return bool(
                conn.execute(
                    text("SELECT has_table_privilege('orbit_app', 'alembic_version', 'SELECT')")
                ).scalar_one()
            )
    finally:
        engine.dispose()


def _due_function_exists(owner_url: str) -> bool:
    engine = create_engine(owner_url)
    try:
        with engine.connect() as conn:
            found = conn.execute(
                text(
                    "SELECT count(*) FROM pg_proc WHERE proname IN"
                    " ('mail_index_due_connections', 'event_reminder_due_connections',"
                    " 'notification_expired_workspaces', 'desktop_login_code_redeem',"
                    " 'desktop_connect_ticket_redeem', 'desktop_handoff_purge')"
                )
            ).scalar_one()
            return int(found) == 6
    finally:
        engine.dispose()


def test_upgrade_downgrade_upgrade(owner_url: str) -> None:
    require_test_database(owner_url)  # downgrade가 개발 DB에 실행되는 것을 막는다
    cfg = alembic_config(owner_url)
    expected = {
        "workspace",
        "conversation",
        "message",
        "run",
        "run_event",
        "run_message",
        "tool_call",
        "approval",
        "execution",
        "checkpoints",
        "checkpoint_blobs",
        "checkpoint_writes",
        "checkpoint_migrations",
        "auth_session",
        "app_user",
        "membership",
        "connection",
        "index_scope",
        "sync_state",
        "source_item",
        "chunk",
        "notification",
        "notification_setting",
        "voice_usage",
        "desktop_login_code",
        "desktop_connect_ticket",
        "desktop_connect_pending",
        "mail_graph_entity",
        "mail_graph_relation",
        "mail_graph_community",
        "mail_graph_extraction",
        "mail_graph_build",
        "procrastinate_jobs",
        "procrastinate_events",
        "procrastinate_workers",
        "procrastinate_periodic_defers",
    }

    try:
        command.upgrade(cfg, "head")
        assert _tables(owner_url) == expected
        assert _due_function_exists(owner_url)

        command.downgrade(cfg, "base")
        assert _tables(owner_url) == set()
        assert not _due_function_exists(owner_url)
        assert _procrastinate_leftovers(owner_url) == 0
        assert not _app_can_read_alembic_version(owner_url)  # 0014 downgrade가 회수한다

        command.upgrade(cfg, "head")
        assert _tables(owner_url) == expected
        assert _due_function_exists(owner_url)
        assert _procrastinate_leftovers(owner_url) > 0
        assert _app_can_read_alembic_version(owner_url)  # 0014가 앱 역할에 읽기 권한을 준다

        engine = create_engine(owner_url)
        try:
            with engine.connect() as conn:
                ext = conn.execute(
                    text("SELECT 1 FROM pg_extension WHERE extname = 'vector'")
                ).first()
                assert ext is not None
        finally:
            engine.dispose()
    finally:
        # 중간에 실패해도 다른 테스트를 위해 head 상태로 되돌린다.
        command.upgrade(cfg, "head")
