import config


def test_env_bool_true_by_default():
    assert config.env_bool("NO_SUCH_ENV_VAR_XYZ", default=True) is True


def test_env_bool_parses_false_variants(monkeypatch):
    for raw in ("false", "False", "0", "no", " FALSE "):
        monkeypatch.setenv("MY_FLAG", raw)
        assert config.env_bool("MY_FLAG", default=True) is False


def test_env_bool_parses_true_variants(monkeypatch):
    for raw in ("true", "1", "yes"):
        monkeypatch.setenv("MY_FLAG", raw)
        assert config.env_bool("MY_FLAG", default=False) is True


def test_shioaji_settings_exist():
    assert isinstance(config.SHIOAJI_API_KEY, str)
    assert isinstance(config.SHIOAJI_SECRET_KEY, str)
    assert isinstance(config.SHIOAJI_SIMULATION, bool)
