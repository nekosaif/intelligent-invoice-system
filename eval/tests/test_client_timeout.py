from eval.client import Api


def test_file_wait_defaults_to_900_s_and_follows_the_env(monkeypatch):
    monkeypatch.delenv("EVAL_FILE_TIMEOUT_S", raising=False)
    assert Api(base_url="https://localhost:1").timeout_s == 900
    monkeypatch.setenv("EVAL_FILE_TIMEOUT_S", "3600")
    assert Api(base_url="https://localhost:1").timeout_s == 3600
    assert Api(base_url="https://localhost:1", timeout_s=5).timeout_s == 5  # an explicit value wins
