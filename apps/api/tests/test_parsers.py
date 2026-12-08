from datetime import UTC, datetime

import pytest

from app.pipeline.parsers import detect_format, normalize_level, parse_iso, parse_line, parse_lines

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)


class TestAccessLogs:
    def test_nginx_combined(self) -> None:
        line = '10.1.2.3 - - [06/Dec/2026:10:15:02 +0000] "GET /api/orders/1234?expand=items HTTP/1.1" 503 512 "-" "curl/8.5" 0.231'
        r = parse_line(line, "nginx", "edge", NOW)
        assert r.ts == datetime(2026, 12, 6, 10, 15, 2, tzinfo=UTC)
        assert r.kind == "http" and r.service == "edge" and r.level == "ERROR"
        assert r.message == "GET /api/orders/<NUM> HTTP_503"
        assert r.attrs == {"status": "503", "endpoint": "GET /api/orders/<NUM>"}
        assert not r.fallback

    def test_apache_common_with_offset_and_levels(self) -> None:
        line = '192.168.0.9 - frank [06/Dec/2026:15:45:00 +0530] "POST /login HTTP/1.0" 401 -'
        r = parse_line(line, "apache", "web", NOW)
        assert r.ts == datetime(2026, 12, 6, 10, 15, tzinfo=UTC)  # +05:30 normalised to UTC
        assert r.level == "WARN" and r.message == "POST /login HTTP_401"
        assert parse_line(line.replace(" 401 ", " 200 "), "apache", "web", NOW).level == "INFO"

    def test_malformed_request_line(self) -> None:
        r = parse_line('1.2.3.4 - - [06/Dec/2026:10:00:00 +0000] "-" 400 0 "-" "-"', "nginx", "edge", NOW)
        assert r.message == "- - HTTP_400"

    def test_mismatched_format_falls_back_to_plain(self) -> None:
        r = parse_line("ERROR something broke", "nginx", "edge", NOW)
        assert r.fallback and r.kind == "app" and r.level == "ERROR" and r.message == "something broke"


class TestJson:
    def test_structured_app_log(self) -> None:
        line = (
            '{"@timestamp":"2026-12-06T10:00:00.250Z","severity":"warning","service":{"name":"pay"},"msg":"Card declined",'
            '"http":{"status_code":402,"method":"post","path":"/api/pay/77"},"host":"pod-1","version":"v1.2.3"}'
        )
        r = parse_line(line, "json", "default", NOW)
        assert r.ts == datetime(2026, 12, 6, 10, 0, 0, 250000, tzinfo=UTC)
        assert r.level == "WARN" and r.service == "pay" and r.message == "Card declined"
        assert r.attrs == {"status": "402", "endpoint": "POST /api/pay/<NUM>", "host": "pod-1", "version": "v1.2.3"}

    def test_error_field_is_appended_and_implies_error_level(self) -> None:
        r = parse_line('{"message":"Request failed","error":{"type":"TimeoutError","message":"upstream"}}', "json", "svc", NOW)
        assert r.message == "Request failed: TimeoutError: upstream" and r.level == "ERROR"

    def test_json_access_log_and_epoch_ms_and_numeric_level(self) -> None:
        r = parse_line('{"ts":1796551200000,"status":500,"method":"GET","url":"https://x.io/a/9?q=1","level":50}', "json", "svc", NOW)
        assert r.kind == "http" and r.message == "GET /a/<NUM> HTTP_500" and r.level == "ERROR"
        assert r.ts == datetime.fromtimestamp(1796551200, UTC)

    @pytest.mark.parametrize("bad", ["[1,2]", "{not json", '"str"'])
    def test_non_objects_fall_back(self, bad: str) -> None:
        assert parse_line(bad, "json", "svc", NOW).fallback


class TestSyslog:
    def test_rfc5424(self) -> None:
        line = '<131>1 2026-12-06T09:30:00.123Z inv-2 inventory-service - - [meta x="1"] Upstream timed out after 5000 ms'
        r = parse_line(line, "syslog", "default", NOW)
        assert r.level == "ERROR"  # 131 % 8 == 3
        assert r.service == "inventory-service" and r.attrs == {"host": "inv-2"}
        assert r.message == "Upstream timed out after 5000 ms"
        assert r.ts == datetime(2026, 12, 6, 9, 30, 0, 123000, tzinfo=UTC)

    def test_rfc3164_and_year_rollover(self) -> None:
        r = parse_line("<38>Dec  6 11:59:00 auth-1 auth-service[812]: User 7 logged in", "syslog", "d", NOW)
        assert (r.service, r.level, r.message) == ("auth-service", "INFO", "User 7 logged in")
        assert r.ts == datetime(2026, 12, 6, 11, 59, tzinfo=UTC)
        jan = datetime(2027, 1, 1, 0, 5, tzinfo=UTC)
        assert parse_line("Dec 31 23:59:00 h app: x", "syslog", "d", jan).ts.year == 2026

    def test_without_priority_level_is_sniffed(self) -> None:
        r = parse_line("Dec  6 10:00:00 host cron[1]: ERROR job failed", "syslog", "d", NOW)
        assert r.level == "ERROR"


class TestPlain:
    def test_spring_boot_line(self) -> None:
        line = "2026-12-06 10:00:00.123 ERROR 1 --- [exec-3] c.s.o.Guard : Could not acquire connection"
        r = parse_line(line, "plain", "orders", NOW)
        assert (r.level, r.message, r.service) == ("ERROR", "Could not acquire connection", "orders")
        assert r.ts == datetime(2026, 12, 6, 10, 0, 0, 123000, tzinfo=UTC)

    def test_bracketed_level_and_service(self) -> None:
        r = parse_line("[2026-12-06T10:00:00Z] [WARNING] [billing] retry 3", "plain", "d", NOW)
        assert (r.level, r.service, r.message) == ("WARN", "billing", "retry 3")

    def test_exception_without_level_is_error_and_missing_ts_is_now(self) -> None:
        r = parse_line("Unhandled IllegalStateException in worker", "plain", "d", NOW)
        assert r.level == "ERROR" and r.ts == NOW

    def test_future_timestamps_are_clamped(self) -> None:
        assert parse_line("2030-01-01T00:00:00Z INFO hi", "plain", "d", NOW).ts == NOW

    def test_stack_traces_fold_into_previous_record(self) -> None:
        lines = [
            "2026-12-06 10:00:00 ERROR Order save failed",
            "java.sql.SQLException: pool exhausted",
            "\tat com.shop.Repo.save(Repo.java:57)",
            "Caused by: java.net.SocketTimeoutException",
            "\t... 12 more",
            "2026-12-06 10:00:01 INFO next",
            "",
        ]
        res = parse_lines(lines, "auto", "orders", NOW)
        assert len(res.records) == 2 and res.skipped == 1
        assert res.records[0].message == "Order save failed"
        assert res.records[0].raw.count("\n") == 4


def test_auto_detection() -> None:
    assert detect_format('{"msg": "x"}') == "json"
    assert detect_format('1.1.1.1 - - [06/Dec/2026:10:00:00 +0000] "GET / HTTP/1.1" 200 1') == "nginx"
    assert detect_format("<13>1 2026-12-06T10:00:00Z h a - - - m") == "syslog"
    assert detect_format("Dec  6 10:00:00 h a: m") == "syslog"
    assert detect_format("just text") == "plain"


def test_levels_and_iso() -> None:
    assert normalize_level("warning") == "WARN" and normalize_level("CRIT") == "FATAL" and normalize_level("weird") == "INFO"
    assert normalize_level(60) == "FATAL" and normalize_level(30) == "INFO" and normalize_level(True) == "INFO"
    assert parse_iso("2026-12-06T10:00:00+02:00") == datetime(2026, 12, 6, 8, tzinfo=UTC)
    assert parse_iso("2026-13-06T10:00:00Z") is None
