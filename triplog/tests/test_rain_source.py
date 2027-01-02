"""RainViewer names its tile server in the answer: only its own hosts, or the one set in RAIN_RV_URL, are asked."""
import io
import json

import pytest


@pytest.fixture
def frames(app_module, monkeypatch):
    import config
    import rain_radar

    def run(host, own="https://api.rainviewer.com/public/weather-maps.json"):
        monkeypatch.setattr(config, "RAIN_RV_URL", own)
        monkeypatch.setattr(rain_radar, "_rv_meta", {"t": 0, "data": None})
        answer = json.dumps({"host": host, "radar": {"past": [{"time": 1, "path": "/v2/radar/1"}]}}).encode()
        monkeypatch.setattr(rain_radar, "_get", lambda url, data=None, timeout=30: ("application/json", answer))
        return rain_radar._rv_frames(1_800_000_000)
    return run


@pytest.mark.parametrize("host", ["file:///data", "http://127.0.0.1:8086", "http://tilecache.rainviewer.com",
                                  "https://rainviewer.com.example", "https://examplerainviewer.com", "https://a@b.example"])
def test_other_hosts_are_not_asked(frames, host):
    assert frames(host) == []


def test_known_hosts(frames):
    assert frames("https://tilecache.rainviewer.com") == [(1, "https://tilecache.rainviewer.com/v2/radar/1")]
    assert frames(None) == [(1, "https://tilecache.rainviewer.com/v2/radar/1")]
    assert frames("http://rain.local:81", own="http://rain.local:81/maps.json") == [(1, "http://rain.local:81/v2/radar/1")]


def test_answers_have_a_size_limit(app_module, monkeypatch):
    import urllib.request

    import rain_radar

    class Answer(io.BytesIO):
        headers = {"Content-Type": "image/png"}
    monkeypatch.setattr(rain_radar, "MAX_ANSWER", 100)
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout: Answer(b"x" * 101))
    with pytest.raises(ValueError):
        rain_radar._get("https://tilecache.rainviewer.com/x")
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout: Answer(b"x" * 100))
    assert len(rain_radar._get("https://tilecache.rainviewer.com/x")[1]) == 100
