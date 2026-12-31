from darnit_baseline.formatters.sarif import result_to_sarif_result


def test_sarif_fingerprint_is_stable_when_status_changes(tmp_path):
    fingerprints = {
        result_to_sarif_result(
            {"id": "OSPS-AC-01.01", "status": status},
            rule_index=0,
            local_path=str(tmp_path),
            repo="demo",
        )["partialFingerprints"]["primaryLocationLineHash"]
        for status in ("WARN", "ERROR", "FAIL")
    }

    assert len(fingerprints) == 1
