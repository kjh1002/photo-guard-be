from photoguard.consent import ChildConsent, effective_consent, exposure_allowed


def test_effective_requires_all_verified_guardians():
    assert not effective_consent([], {})
    assert effective_consent(["a"], {"a": True})
    assert not effective_consent(["a", "b"], {"a": True})          # 한 명 미응답
    assert not effective_consent(["a", "b"], {"a": True, "b": False})  # 한 명 철회


def test_exposure_blocks_regranted_old_version():
    snap = {"c1": 3}
    assert exposure_allowed(snap, {"c1": ChildConsent(True, 3)})
    assert not exposure_allowed(snap, {"c1": ChildConsent(False, 4)})  # 철회
    assert not exposure_allowed(snap, {"c1": ChildConsent(True, 5)})   # 재동의해도 옛 버전은 차단
    assert not exposure_allowed(snap, {})
    assert exposure_allowed({}, {})                                     # 노출 아동 없음
