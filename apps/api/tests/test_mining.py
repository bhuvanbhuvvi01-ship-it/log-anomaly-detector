"""Masking, Drain template mining and the embedder."""

import pytest

from app.pipeline.drain import PARAM, Change, Drain
from app.pipeline.embedding import EMBEDDING_DIM, anchors, cosine, embed, features
from app.pipeline.masking import mask, mask_path


class TestMasking:
    @pytest.mark.parametrize(
        ("raw", "masked"),
        [
            ("id=550e8400-e29b-41d4-a716-446655440000 done", "id=<UUID> done"),
            ("from 10.0.0.12:5432 and 192.168.1.1", "from <IP> and <IP>"),
            ("peer fe80::1 and 2001:db8:0:0:0:0:2:1", "peer <IP> and <IP>"),
            ("at 2026-12-06T10:00:00.123Z ok", "at <TS> ok"),
            ("[06/Dec/2026:10:00:00 +0000]", "[<TS>]"),
            ("tick 10:00:00", "tick <TS>"),
            ("ptr 0x7ffde4 sha 9f86d081884c7d65", "ptr <HEX> sha <HEX>"),
            ("took 30000ms, retry 3/5, load 97.5%", "took <NUM>ms, retry <NUM>/<NUM>, load <NUM>%"),
            ("GET /api/orders/123?x=1", "GET /api/orders/<NUM>?x=<NUM>"),
            ("mail bob.smith@example.co.uk now", "mail <EMAIL> now"),
            ("HikariPool-1 timeout", "HikariPool-<NUM> timeout"),
        ],
    )
    def test_variables_are_masked(self, raw: str, masked: str) -> None:
        assert mask(raw) == masked

    @pytest.mark.parametrize("kept", ["HTTP_503", "v2.14.0", "sha256", "utf8 ipv4", "deadbeef", "SKU-ABC"])
    def test_vocabulary_is_kept(self, kept: str) -> None:
        assert mask(kept) == kept

    def test_mask_path(self) -> None:
        assert mask_path("/users/42/orders/550e8400-e29b-41d4-a716-446655440000?page=2#top") == "/users/<NUM>/orders/<UUID>"
        assert mask_path("") == "/"


class TestDrain:
    def test_clusters_and_generalises(self) -> None:
        d = Drain(depth=4, similarity=0.5)
        a, ch1 = d.add("User login alice from <IP>")
        b, ch2 = d.add("User login bob from <IP>")
        assert ch1 is Change.CREATED and ch2 is Change.UPDATED and a is b
        assert a.template == f"User login {PARAM} from <IP>" and a.size == 2
        c, ch3 = d.add("User login carol from <IP>")
        assert c is a and ch3 is Change.NONE

    def test_prefix_tokens_route_literally(self) -> None:
        """The first depth-2 tokens pick the leaf (standard Drain); variables there need masking."""
        d = Drain(depth=4)
        a, _ = d.add("User alice logged in")
        b, _ = d.add("User bob logged in")
        assert a is not b
        deeper = Drain(depth=3)
        c, _ = deeper.add("User alice logged in")
        e, _ = deeper.add("User bob logged in")
        assert c is e

    def test_different_lengths_and_dissimilar_messages_split(self) -> None:
        d = Drain()
        x, _ = d.add("Connection reset by peer")
        y, _ = d.add("Connection reset by remote peer")  # different token count -> separate leaf
        z, _ = d.add("Disk quota exceeded for volume")
        w, _ = d.add("Connection refused to service")  # same length/prefix as x but < 50 % similar
        assert len({id(x), id(y), id(z), id(w)}) == 4

    def test_similarity_threshold(self) -> None:
        strict = Drain(similarity=0.9)
        a, _ = strict.add("job run alpha finished")
        b, _ = strict.add("job run beta finished")  # 3/4 = 0.75 < 0.9
        assert a is not b
        loose = Drain(similarity=0.7)
        c, _ = loose.add("job run alpha finished")
        e, _ = loose.add("job run beta finished")
        assert c is e

    def test_tokens_with_digits_route_through_wildcard_node(self) -> None:
        d = Drain(depth=4)
        a, _ = d.add("v1 cache warmed")
        b, _ = d.add("v2 cache warmed")
        assert a is b and a.template == f"{PARAM} cache warmed"
        assert set(d.root.children["3"].children) == {PARAM}

    def test_max_children_overflows_into_wildcard(self) -> None:
        d = Drain(depth=3, max_children=3)
        for word in ("alpha", "beta", "gamma", "delta", "epsilon"):
            d.add(f"{word} started")
        node = d.root.children["2"]
        assert len(node.children) <= 3 and PARAM in node.children

    def test_http_status_anchors_never_generalise(self) -> None:
        d = Drain()
        ok, _ = d.add("GET /api/orders/<NUM> HTTP_200")
        err, _ = d.add("GET /api/orders/<NUM> HTTP_503")
        assert ok is not err and ok.template.endswith("HTTP_200") and err.template.endswith("HTTP_503")

    def test_restored_templates_match_new_lines(self) -> None:
        d = Drain()
        restored = d.add_template(f"Order {PARAM} persisted in <NUM> ms", "sig_1")
        got, change = d.add("Order abc persisted in <NUM> ms")
        assert got is restored and change is Change.NONE and got.signature_id == "sig_1"

    def test_depth_validation_and_empty_message(self) -> None:
        with pytest.raises(ValueError):
            Drain(depth=2)
        c, _ = Drain().add("")
        assert c.template == ""


class TestEmbedding:
    def test_deterministic_unit_vectors(self) -> None:
        v = embed("Could not acquire connection from pool HikariPool-<NUM>")
        assert len(v) == EMBEDDING_DIM and v == embed("Could not acquire connection from pool HikariPool-<NUM>")
        assert abs(sum(x * x for x in v) - 1) < 1e-9
        assert abs(sum(x * x for x in embed("")) - 1) < 1e-9

    def test_near_duplicates_are_closer_than_unrelated(self) -> None:
        a = embed("Could not acquire connection from pool HikariPool-<NUM> after <NUM>ms")
        b = embed("Could not acquire a database connection from pool HikariPool-<NUM> after <NUM>ms")
        c = embed("Order <NUM> persisted in <NUM> ms")
        assert cosine(a, b) > 0.8 > 0.3 > cosine(a, c)

    def test_concepts_and_stems_bridge_vocabulary(self) -> None:
        q = embed("database connection timeout")
        pool = embed("HikariPool-<NUM> - Connection is not available, request timed out after <NUM>ms.")
        unrelated = embed("User <NUM> logged in from <IP>")
        assert cosine(q, pool) > 0.3 > 0.05 > cosine(q, unrelated)
        assert {"k:timeout", "t:connect"} <= set(features("connection timed out"))

    def test_camel_case_subwords(self) -> None:
        f = features("NullPointerException thrown")
        assert {"s:null", "s:pointer", "s:exception", "u:nullpointerexception", "b:nullpointerexception_thrown"} <= set(f)

    def test_anchors(self) -> None:
        assert anchors("GET /x HTTP_503") == {"HTTP_503"}
        assert anchors("failed: java.lang.NullPointerException: x") == {"NullPointerException"}
        assert anchors("all good") == frozenset()
        assert cosine([0.0, 0.0], [1.0, 0.0]) == 0.0
