from concurrent.futures import ThreadPoolExecutor

from blendstead_coordinator.config import TOKEN_FILE, load_or_create_token


def test_token_created_once_and_reused(tmp_path, monkeypatch):
    monkeypatch.delenv("BLENDSTEAD_TOKEN", raising=False)
    first = load_or_create_token(tmp_path)
    assert len(first) >= 40
    assert load_or_create_token(tmp_path) == first
    assert (tmp_path / TOKEN_FILE).read_text().strip() == first


def test_concurrent_first_run_agrees_on_one_token(tmp_path, monkeypatch):
    monkeypatch.delenv("BLENDSTEAD_TOKEN", raising=False)
    with ThreadPoolExecutor(8) as pool:
        tokens = set(pool.map(lambda _: load_or_create_token(tmp_path), range(8)))
    assert len(tokens) == 1


def test_env_token_wins(tmp_path, monkeypatch):
    monkeypatch.setenv("BLENDSTEAD_TOKEN", "  from-env \n")
    assert load_or_create_token(tmp_path) == "from-env"
    assert not (tmp_path / TOKEN_FILE).exists()
