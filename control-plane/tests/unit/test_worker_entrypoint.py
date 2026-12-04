from pathlib import Path


def test_worker_entrypoint_has_a_separate_process_contract() -> None:
    source = Path(__file__).parents[2].joinpath("worker_main.py").read_text()
    assert "WorkerManager(process_count=1)" in source
    assert "await manager.start()" in source
    assert "await manager.stop()" in source


def test_api_process_role_is_explicitly_configurable() -> None:
    from app.core.config import settings

    assert settings.api.process_role in {"api", "worker", "all"}
