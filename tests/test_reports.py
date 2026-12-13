"""Template police report: it mentions an evidence photo only when one exists."""


def _inc(**kw):
    base = {"severity": "severe", "object_classes": ["car", "motorcycle"],
            "recommended_hospital": {"name": "H", "eta_min": 5, "trauma_center": True, "icu": True},
            "location": {"lat": 12.9, "lon": 80.1}, "timestamp": "t"}
    return {**base, **kw}


def test_no_photo_no_photo_claim():
    from llm_engine import _fallback_reports
    r = _fallback_reports(_inc(photo_path=None))["police_report"]
    assert "Evidence photo captured" not in r and "No evidence photo captured yet" in r


def test_photo_gives_photo_line():
    from llm_engine import _fallback_reports
    r = _fallback_reports(_inc(photo_path="incident_evidence/x.jpg"))["police_report"]
    assert "Evidence photo captured" in r


def test_pole_incident_without_photo_does_not_claim_attachment():
    from llm_engine import _fallback_reports
    ctx = {"detected_by": ["P01"], "event_type": "crash", "fused_confidence": 0.9}
    r = _fallback_reports(_inc(source_context=ctx))["police_report"]
    assert "attached" not in r and "Evidence photo captured" not in r
    r2 = _fallback_reports(_inc(source_context=ctx, evidence=[{"path": "a.jpg"}]))["police_report"]
    assert "Evidence photo captured" in r2
