"""Configuration loader — everything tunable lives in config.json."""
import json
import os

DEFAULT_PATH = os.path.join(os.path.dirname(
    os.path.abspath(__file__)), "config.json")


class Config:
    """Dot-access wrapper around the JSON config."""

    def __init__(self, data: dict):
        self._data = data

    def __getattr__(self, item):
        try:
            val = self._data[item]
        except KeyError:
            raise AttributeError(f"Config key missing: {item}")
        if isinstance(val, dict):
            return Config(val)
        return val

    def get(self, key, default=None):
        val = self._data.get(key, default)
        if isinstance(val, dict):
            return Config(val)
        return val

    def raw(self) -> dict:
        return self._data


def load_config(path: str = DEFAULT_PATH) -> Config:
    with open(path, "r", encoding="utf-8") as f:
        return Config(json.load(f))
