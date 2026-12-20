from types import SimpleNamespace

from openpilot.selfdrive.hioniq.hioniq_bridge.frame import TrackMotion, _track_cars


def test_slow_returns_require_continuous_motion_history():
    motion = TrackMotion()

    def cars(n, speed, d=12, source="front"):
        point = SimpleNamespace(trackId=7, dRel=d, yRel=0, vRel=0, aRel=0, radarSource=source)
        tracks = SimpleNamespace(points=[] if speed is None else [point])
        return _track_cars(tracks, speed, 0, n * 50000, motion=motion)

    assert not cars(0, 0)
    for _ in range(3):
        assert cars(1, 6)
    assert not cars(2, 4)
    for n in range(3, 6):
        assert "movingHistory" not in cars(n, 6)[0].to_wire()
    for n in range(6, 12):
        assert cars(n, max(0, 10 - n))[0].to_wire()["movingHistory"]
    assert not cars(12, 0, source="corner")
    assert not cars(12, 0, d=30)
    for n in range(13, 16):
        cars(n, 6)
    assert not cars(16, None)
    assert not cars(17, 0)
    for n in range(18, 21):
        cars(n, 6)
    assert not cars(30, 0)
