"""Tests for Issue #262 Phase 2: Go urfave/cli, kingpin, gRPC, and message consumers."""

from __future__ import annotations

import json
from pathlib import Path

from darnit_baseline.threat_model.discovery_models import EntryPointKind
from darnit_baseline.threat_model.file_discovery import ScannedFile
from darnit_baseline.threat_model.grouping import (
    group_by_cli_family,
    group_by_grpc_service,
    group_by_message_consumer,
    group_by_query_id,
)
from darnit_baseline.threat_model.parsing import parse_source
from darnit_baseline.threat_model.ranking import (
    apply_cap,
    assign_stride_for_cli_families,
    assign_stride_for_grpc_services,
    assign_stride_for_message_consumers,
    rank_findings,
)
from darnit_baseline.threat_model.renderers.common import GeneratorOptions
from darnit_baseline.threat_model.renderers.raw_json import render_raw_json
from darnit_baseline.threat_model.renderers.summary import render_summary
from darnit_baseline.threat_model.ts_discovery import (
    _collect_go_imports,
    _extract_go_grpc_entries,
    _extract_go_kingpin_commands,
    _extract_go_message_consumers,
    _is_excluded_go_file,
    discover_all,
    is_grpc_file,
    is_kingpin_file,
    is_urfave_cli_file,
)
from darnit_baseline.threat_model.ts_generators import (
    generate_json_summary,
    generate_markdown_threat_model,
    generate_sarif_threat_model,
)

FIXTURES = Path(__file__).parent / "fixtures"


class TestImportGates:
    def test_urfave_cli_import_gate(self) -> None:
        assert is_urfave_cli_file({"github.com/urfave/cli"}) is True
        assert is_urfave_cli_file({"github.com/urfave/cli/v2"}) is True
        assert is_urfave_cli_file({"github.com/urfave/cli/v3"}) is True
        assert is_urfave_cli_file({"github.com/spf13/cobra"}) is False

    def test_kingpin_import_gate(self) -> None:
        assert is_kingpin_file({"gopkg.in/alecthomas/kingpin.v2"}) is True
        assert is_kingpin_file({"github.com/alecthomas/kingpin/v2"}) is True
        assert is_kingpin_file({"net/http"}) is False

    def test_grpc_import_gate(self) -> None:
        assert is_grpc_file({"google.golang.org/grpc"}) is True
        assert is_grpc_file({"google.golang.org/grpc/credentials"}) is True
        assert is_grpc_file({"net/http"}) is False


class TestUrfaveCliDiscovery:
    def test_discovers_app_nested_commands_and_hooks(self) -> None:
        result = discover_all(FIXTURES / "go_urfave_cli")
        cli_eps = [ep for ep in result.entry_points if ep.kind == EntryPointKind.CLI_COMMAND]
        names = {ep.name for ep in cli_eps}
        assert "ctl" in names  # App with Before hook
        assert "serve" in names
        assert "serve start" in names  # Nested slice-elided subcommand
        assert "migrate" in names
        assert "formatConfig" not in names
        assert all(ep.framework == "urfave/cli" for ep in cli_eps)

        # Metadata records Usage and lifecycle hooks.
        assert any("hooks: Before" in md.get("short", "") for md in result.cobra_command_metadata.values())

        # Grouping + STRIDE heuristic (os/exec -> Elevation of Privilege).
        families = group_by_cli_family(result.entry_points)
        assert len(families) == 1
        assign_stride_for_cli_families(families, result.cobra_file_imports)
        assert "Elevation of Privilege" in families[0].stride_categories


class TestKingpinDiscovery:
    def test_discovers_commands_and_subcommands_excludes_flags(self) -> None:
        result = discover_all(FIXTURES / "go_kingpin")
        cli_eps = [ep for ep in result.entry_points if ep.kind == EntryPointKind.CLI_COMMAND]
        names = {ep.name for ep in cli_eps}
        assert names == {"register", "post", "image"}
        assert "debug" not in names  # app.Flag("debug", ...) must not be matched
        assert all(ep.framework == "kingpin" for ep in cli_eps)

        # Chained .Action(...) detected in metadata.
        assert any("Action handler" in md.get("short", "") for md in result.cobra_command_metadata.values())

    def test_excludes_exec_command_and_unrelated_receivers(self, tmp_path: Path) -> None:
        src = b"""package main
import (
    "os/exec"
    "gopkg.in/alecthomas/kingpin.v2"
)
func main() {
    app := kingpin.New("tool", "desc")
    sub := app.Command("deploy", "Deploy service").Action(runDeploy)
    sub.Command("canary", "Canary deploy")
    _ = exec.Command("git", "status")
    _ = otherPkg.Command("unrelated", "arg")
}
func addClause(c *kingpin.CmdClause) {
    c.Command("nested", "Nested via param")
}
"""
        f = ScannedFile(path=tmp_path / "main.go", relpath="main.go", language="go")
        tree = parse_source("go", src)
        imports = _collect_go_imports(src, tree)
        eps = _extract_go_kingpin_commands(f, src, tree, imports)
        names = {ep.name for ep in eps}
        assert names == {"deploy", "canary", "nested"}
        assert "git" not in names
        assert "unrelated" not in names


class TestGrpcDiscovery:
    def test_discovers_services_and_excludes_generated_and_test_files(self) -> None:
        result = discover_all(FIXTURES / "go_grpc_service")
        grpc_eps = [ep for ep in result.entry_points if ep.kind == EntryPointKind.GRPC_SERVICE]
        names = {ep.name for ep in grpc_eps}
        assert names == {"Greeter", "Admin"}
        assert "TestOnly" not in names  # server_test.go excluded
        assert all(ep.location.file == "server.go" for ep in grpc_eps)  # pb/greeter_grpc.pb.go excluded
        # TLS + generic interceptors must NOT suppress Spoofing findings.
        assert all(ep.has_auth_decorator is False for ep in grpc_eps)

        groups = group_by_grpc_service(result.entry_points, result.grpc_metadata)
        assert len(groups) == 2
        assign_stride_for_grpc_services(groups)
        for g in groups:
            assert g.has_interceptors is True
            assert g.has_tls is True
            assert "UnaryInterceptor" in g.interceptors
            assert "Spoofing" in g.stride_categories

    def test_multiple_grpc_servers_do_not_leak_metadata(self, tmp_path: Path) -> None:
        src = b"""package main
import (
    "google.golang.org/grpc"
    pb "example.com/pb"
)
func start(creds any) {
    publicSrv := grpc.NewServer()
    adminSrv := grpc.NewServer(grpc.UnaryInterceptor(auth), grpc.Creds(creds))
    pb.RegisterPublicServer(publicSrv, &pub{})
    pb.RegisterAdminServer(adminSrv, &adm{})
}
"""
        f = ScannedFile(path=tmp_path / "srv.go", relpath="srv.go", language="go")
        tree = parse_source("go", src)
        imports = _collect_go_imports(src, tree)
        grpc_md: dict = {}
        eps = _extract_go_grpc_entries(f, src, tree, imports, grpc_metadata=grpc_md)
        groups = {g.service_name: g for g in group_by_grpc_service(eps, grpc_md)}
        assert groups["Public"].has_interceptors is False
        assert groups["Public"].has_tls is False
        assert groups["Admin"].has_interceptors is True
        assert groups["Admin"].has_tls is True

    def test_comments_and_strings_do_not_trigger_grpc_tls_or_interceptors(self, tmp_path: Path) -> None:
        src = b"""package main
import (
    "google.golang.org/grpc"
    pb "example.com/pb"
)
func start() {
    /* grpc.Creds(creds) grpc.UnaryInterceptor(auth) */
    _ = "grpc.Creds(creds) grpc.StreamInterceptor(x)"
    s := grpc.NewServer(
        // grpc.Creds(creds)
        grpc.MaxRecvMsgSize(1024),
    )
    pb.RegisterEchoServer(s, &echo{})
}
"""
        f = ScannedFile(path=tmp_path / "srv.go", relpath="srv.go", language="go")
        tree = parse_source("go", src)
        imports = _collect_go_imports(src, tree)
        grpc_md: dict = {}
        eps = _extract_go_grpc_entries(f, src, tree, imports, grpc_metadata=grpc_md)
        groups = {g.service_name: g for g in group_by_grpc_service(eps, grpc_md)}
        assert groups["Echo"].has_interceptors is False
        assert groups["Echo"].has_tls is False
        assert groups["Echo"].interceptors == ()


class TestMessageConsumerDiscovery:
    def test_discovers_kafka_nats_sqs_pubsub_and_excludes_producers_and_unrelated(self) -> None:
        result = discover_all(FIXTURES / "go_message_consumers")
        msg_eps = [ep for ep in result.entry_points if ep.kind == EntryPointKind.MESSAGE_HANDLER]
        frameworks = {ep.framework for ep in msg_eps}
        assert frameworks == {"kafka", "nats", "aws-sqs", "gcp-pubsub"}

        # Ensure unrelated.go (localBus.Subscribe), client_init_only.go, and producers are NOT discovered.
        files = {ep.location.file for ep in msg_eps}
        assert "unrelated.go" not in files
        assert "client_init_only.go" not in files
        names = {ep.name for ep in msg_eps}
        assert not any("SendMessage" in n or "Publish" in n or "Produce" in n for n in names)

        # Verify specific topics/subjects extracted.
        routes = {ep.route_path for ep in msg_eps}
        assert "orders, returns" in routes
        assert "events" in routes
        assert "updates" in routes
        assert "jobs" in routes
        assert "https://sqs.us-east-1.amazonaws.com/123456/orders" in routes
        assert "ordersSub" in routes
        assert "init-only-reader" not in routes
        assert "init-only-kgo" not in routes

        groups = group_by_message_consumer(result.entry_points)
        assign_stride_for_message_consumers(groups)
        assert len(groups) == 6
        assert all(g.needs_reviewer_attention for g in groups)
        assert all("Tampering" in g.stride_categories for g in groups)

    def test_sarama_and_nats_in_same_file_not_misclassified(self, tmp_path: Path) -> None:
        src = b"""package main
import (
    "github.com/IBM/sarama"
    "github.com/nats-io/nats.go"
)
func run(nc *nats.Conn, cg sarama.ConsumerGroup) {
    nc.Subscribe("updates", func(m *nats.Msg) {})
    cg.Consume(ctx, []string{"orders"}, &h{})
}
"""
        f = ScannedFile(path=tmp_path / "both.go", relpath="both.go", language="go")
        tree = parse_source("go", src)
        imports = _collect_go_imports(src, tree)
        eps = _extract_go_message_consumers(f, src, tree, imports)
        by_topic = {ep.route_path: ep.framework for ep in eps}
        assert by_topic["updates"] == "nats"
        assert by_topic["orders"] == "kafka"

    def test_franz_go_polling_uses_consume_topics_metadata(self, tmp_path: Path) -> None:
        src = b"""package main
import "github.com/twmb/franz-go/pkg/kgo"
func poll(ctx any) {
    cl, _ := kgo.NewClient(
        kgo.SeedBrokers("localhost:9092"),
        kgo.ConsumerGroup("workers"),
        kgo.ConsumeTopics("telemetry"),
    )
    _ = cl.PollFetches(ctx)
}
"""
        f = ScannedFile(path=tmp_path / "kgo.go", relpath="kgo.go", language="go")
        tree = parse_source("go", src)
        imports = _collect_go_imports(src, tree)
        eps = _extract_go_message_consumers(f, src, tree, imports)
        assert len(eps) == 1
        assert eps[0].framework == "kafka"
        assert eps[0].route_path == "telemetry"
        assert eps[0].name == "PollFetches(telemetry)"

    def test_kafka_reader_and_sqs_keyed_fields_ignore_other_strings(self, tmp_path: Path) -> None:
        src = b"""package main
import (
    "context"
    "github.com/segmentio/kafka-go"
    "github.com/aws/aws-sdk-go-v2/aws"
    "github.com/aws/aws-sdk-go-v2/service/sqs"
)
func run(ctx context.Context, client *sqs.Client) {
    r := kafka.NewReader(kafka.ReaderConfig{
        Brokers: []string{"localhost:9092"},
        GroupID: "workers",
        Topic: "events",
    })
    _, _ = r.ReadMessage(ctx)

    _, _ = client.ReceiveMessage(ctx, &sqs.ReceiveMessageInput{
        ReceiveRequestAttemptId: aws.String("attempt-1"),
        QueueUrl: aws.String("https://sqs.us-east-1.amazonaws.com/123/orders"),
    })
}
"""
        f = ScannedFile(path=tmp_path / "msg.go", relpath="msg.go", language="go")
        tree = parse_source("go", src)
        imports = _collect_go_imports(src, tree)
        eps = _extract_go_message_consumers(f, src, tree, imports)
        routes = {ep.framework: ep.route_path for ep in eps}
        assert routes["kafka"] == "events"
        assert routes["aws-sqs"] == "https://sqs.us-east-1.amazonaws.com/123/orders"

    def test_confluent_and_nats_subscribe_disambiguated_in_same_file(self, tmp_path: Path) -> None:
        src = b"""package main
import (
    "github.com/confluentinc/confluent-kafka-go/v2/kafka"
    "github.com/nats-io/nats.go"
)
func run(c *kafka.Consumer, nc *nats.Conn) {
    _ = c.Subscribe("orders", rebalanceCb)
    _, _ = nc.Subscribe("updates", msgCb)
}
"""
        f = ScannedFile(path=tmp_path / "mixed_sub.go", relpath="mixed_sub.go", language="go")
        tree = parse_source("go", src)
        imports = _collect_go_imports(src, tree)
        eps = _extract_go_message_consumers(f, src, tree, imports)
        by_topic = {ep.route_path: ep.framework for ep in eps}
        assert by_topic["orders"] == "kafka"
        assert by_topic["updates"] == "nats"


class TestGeneratedFileFiltering:
    def test_excludes_generated_and_test_files_keeps_handwritten(self) -> None:
        assert _is_excluded_go_file("pkg/foo_test.go", b"package pkg\n") is True
        assert _is_excluded_go_file("pb/greeter.pb.go", b"package pb\n") is True
        assert _is_excluded_go_file("pb/greeter_grpc.pb.go", b"package pb\n") is True
        assert _is_excluded_go_file(
            "gen/types.go",
            b"// Code generated by mockgen. DO NOT EDIT.\r\npackage gen\n",
        ) is True
        assert _is_excluded_go_file("pb.go", b"package pb\n// handwritten\n") is False
        assert _is_excluded_go_file("internal/server.go", b"package server\n") is False


class TestMultiFrameworkCliGroupingAndSarif:
    def test_unrelated_cli_frameworks_in_same_dir_stay_separate(self, tmp_path: Path) -> None:
        (tmp_path / "cobra.go").write_text(
            'package main\nimport "github.com/spf13/cobra"\n'
            'var c = &cobra.Command{Use: "alpha"}\n'
        )
        (tmp_path / "urfave.go").write_text(
            'package main\nimport "github.com/urfave/cli/v2"\n'
            'var u = &cli.Command{Name: "beta"}\n'
        )
        result = discover_all(tmp_path)
        families = group_by_cli_family(result.entry_points)
        assert len(families) == 2
        assign_stride_for_cli_families(families, result.cobra_file_imports)
        sarif = json.loads(generate_sarif_threat_model(result, [], cli_families=families))
        rule_ids = {r["ruleId"] for r in sarif["runs"][0]["results"]}
        assert rule_ids == {"cobra.cli_family", "go.cli_family"}

        summary_json = json.loads(
            generate_json_summary(result, [], None, cli_families=families)
        )
        cli_findings = [f for f in summary_json["findings"] if f.get("kind") == "cli_command"]
        queries_by_member = {f["members"][0]["name"]: f["source_query"] for f in cli_findings}
        assert queries_by_member["alpha"] == "go.entry.cobra_command_literal"
        assert queries_by_member["beta"] == "go.entry.urfave_cli_literal"


class TestReadmeCoverageTable:
    def test_readme_table_has_no_blank_lines_or_duplicate_python_cli_rows(self) -> None:
        readme = (Path(__file__).resolve().parents[3] / "README.md").read_text(encoding="utf-8")
        section = readme.split("### Threat-model coverage scope", 1)[1].split("## How to Use Darnit", 1)[0]
        # Extract the contiguous table block starting at '| Project shape |'
        start = next(i for i, ln in enumerate(section.splitlines()) if ln.startswith("| Project shape"))
        lines = section.splitlines()[start:]
        table_rows: list[str] = []
        for ln in lines:
            if not ln.startswith("|"):
                break
            table_rows.append(ln)
        assert any("urfave/cli" in r and "kingpin" in r for r in table_rows)
        assert any("gRPC" in r and "Not modeled" not in r for r in table_rows)
        python_cli_rows = [r for r in table_rows if "Python CLI frameworks" in r]
        assert len(python_cli_rows) == 1
        assert "darnitdevorg/darnit" in python_cli_rows[0]
        assert "kusari-oss/darnit" not in "\n".join(table_rows)


class TestMixedPhase2Rendering:
    def test_markdown_json_and_sarif_include_all_shapes(self) -> None:
        root = FIXTURES / "go_mixed"
        result = discover_all(root)
        ranked = rank_findings(result.findings)
        emitted, overflow = apply_cap(ranked, max_findings=50)

        cli_families = group_by_cli_family(result.entry_points)
        assign_stride_for_cli_families(cli_families, result.cobra_file_imports)
        grpc_groups = group_by_grpc_service(result.entry_points, result.grpc_metadata)
        assign_stride_for_grpc_services(grpc_groups)
        msg_groups = group_by_message_consumer(result.entry_points)
        assign_stride_for_message_consumers(msg_groups)

        # Single-file Markdown
        md = generate_markdown_threat_model(
            repo_path=str(root),
            result=result,
            capped_findings=emitted,
            overflow=overflow,
            options=GeneratorOptions(),
            cli_families=cli_families,
            grpc_groups=grpc_groups,
            message_groups=msg_groups,
        )
        assert "### HTTP Entry Points" in md
        assert "### CLI Entry Points" in md
        assert "### gRPC Entry Points" in md
        assert "### Message Consumer Entry Points" in md
        assert "Metrics" in md
        assert "alerts" in md
        assert "heuristic — needs reviewer attention" in md

        # Multi-file SUMMARY.md
        summary = render_summary(
            groups=group_by_query_id(ranked),
            sidecar_matches={},
            result=result,
            options=GeneratorOptions(),
            overflow_hint=overflow,
            repo_path=str(root),
            cli_families=cli_families,
            grpc_groups=grpc_groups,
            message_groups=msg_groups,
        )
        assert "### CLI Entry Points" in summary
        assert "### gRPC Entry Points" in summary
        assert "### Message Consumer Entry Points" in summary

        # SARIF
        sarif = json.loads(
            generate_sarif_threat_model(
                result,
                emitted,
                cli_families=cli_families,
                grpc_groups=grpc_groups,
                message_groups=msg_groups,
            )
        )
        rule_ids = {r["ruleId"] for r in sarif["runs"][0]["results"]}
        assert "cobra.cli_family" in rule_ids
        assert "go.grpc_service" in rule_ids
        assert "go.message_consumer" in rule_ids
        for r in sarif["runs"][0]["results"]:
            if r["ruleId"] in ("cobra.cli_family", "go.grpc_service", "go.message_consumer"):
                assert r["level"] == "note"

        # JSON summary & raw-findings.json
        summary_json = json.loads(
            generate_json_summary(
                result,
                emitted,
                overflow,
                cli_families=cli_families,
                grpc_groups=grpc_groups,
                message_groups=msg_groups,
            )
        )
        kinds = {f.get("kind") for f in summary_json["findings"] if "kind" in f}
        assert kinds == {"cli_command", "grpc_service", "message_handler"}

        raw_json = json.loads(render_raw_json(result, ranked, {}, repo_path=str(root)))
        ep_kinds = {ep["kind"] for ep in raw_json["entry_points"]}
        assert ep_kinds == {"http_route", "cli_command", "grpc_service", "message_handler"}
