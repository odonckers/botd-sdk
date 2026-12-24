"""Replay the public Wire v1 corpus through two independent native processes."""

import json
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

import botd

CORPUS = Path(__file__).with_name("wire-v1.jsonl")


@contextmanager
def process(argv, env=None):
    with subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env) as child:
        try:
            yield child
        finally:
            if child.poll() is None:
                child.terminate()
            child.wait(timeout=5)


def step(probe, op, **fields):
    probe.stdin.write(json.dumps(dict(op=op, **fields)).encode() + b"\n")
    probe.stdin.flush()
    return json.loads(probe.stdout.readline())


def feed(probe, *frames):
    data = b"".join(botd.encode_frame(f) for f in frames)
    return step(probe, "feed", data=data.hex())


def decoded(state):
    return botd.FrameReader().push(bytes.fromhex(state["wire"]))


def committed(state):
    return {key: state[key] for key in ("version", "sequence", "turns", "items", "pending")}


def malformed(probe):
    for data in (b"\x01\0\0\x01", b"\0\0\0\x01\xff", b"\0\0\0\x01{"):
        try:
            botd.FrameReader().push(data)
        except (botd.BotdError, ValueError):
            pass
        else:
            raise AssertionError("reference accepted invalid frame")
        step(probe, "open")
        state = step(probe, "feed", data=data.hex())
        assert state["error"] == "malformed" and not state["live"]
    step(probe, "open")
    assert not step(probe, "feed", data="0000000501")["wire"]
    assert step(probe, "lost")["error"] == "malformed"


def replay(executable):
    hello, initial, delta1, delta2, record, opened, snapshot, refused = [
        json.loads(line) for line in CORPUS.read_text().splitlines()
    ]
    stream = initial["body"]["stream"]
    reference = botd.thread_from_snapshot(stream)
    with process([executable, stream["id"]]) as first, process([executable, stream["id"]]) as second:
        for probe in (first, second):
            assert decoded(step(probe, "open"))[0]["protocol"] == 1
            attach, credit = decoded(feed(probe, hello))
            assert attach["body"]["target"]["thread"] == stream["id"] and credit["type"] == "credit"
            assert feed(probe, initial)["live"]
        raw = botd.encode_frame(delta1)
        split = raw.index("é".encode()) + 1
        decoder = botd.FrameReader()
        for part in (raw[:2], raw[2:split]):
            assert not decoder.push(part)
            assert not step(first, "feed", data=part.hex())["streaming"]
        tail = raw[split:] + botd.encode_frame(delta2)
        for d in decoder.push(tail):
            reference = botd.apply_delta(reference, d["delta"])
        state = step(first, "feed", data=tail.hex())
        assert state["streaming"][0]["text"] == reference.streaming[0].text == "héllo"
        for f in (record, opened):
            reference = botd.apply_thread_record(reference, f["body"])
            assert reference is not None
            state = feed(first, f)
            assert state == feed(first, f)
        assert not state["streaming"] and state["version"] == reference.stream["version"]
        assert state["pending"][0]["id"] == reference.thread["requests"][0]["id"]
        assert state["items"][-1]["text"] == reference.thread["items"][-1]["content"]["harness"]["text"]

        # The other process missed the item. Require resubscription, then ignore the obsolete stream.
        gap = feed(second, opened)
        assert not gap["live"] and not gap["pending"]
        stop, start, credit = decoded(gap)
        assert stop["body"]["method"] == "unsubscribe" and "after" not in start["body"]
        assert not feed(second, initial)["live"]
        restored = feed(second, dict(snapshot, subscription=start["body"]["subscription"]))
        assert committed(state) == committed(restored)
        for probe, current in ((first, state), (second, restored)):
            old = current["epoch"]
            assert not step(probe, "lost")["pending"]
            step(probe, "open")
            feed(probe, hello)
            current = feed(probe, snapshot)
            assert committed(current) == committed(state)
            choice = {"command": botd.command_id(), "id": state["pending"][0]["id"], "option": "allow_once"}
            assert not step(probe, "answer", epoch=old, **choice)["wire"]
            (action,) = decoded(step(probe, "answer", epoch=current["epoch"], **choice))
            assert action["body"]["command"]["type"] == "answer_request"
            assert action["id"] == refused["id"]
            rejected = feed(probe, refused)
            assert rejected["error"] == refused["code"] and rejected["pending"] == state["pending"]
            malformed(probe)
        print("PASS two processes, fragmented UTF-8, deltas, duplicate, gap, reconnect, stale choice, error and EOF")


if __name__ == "__main__":
    replay(sys.argv[1])
