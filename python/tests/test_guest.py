import asyncio
import hashlib
import json
import ssl

import pytest

import botd

COMMAND, BOT = botd.command_id(), botd.command_id()
TOKEN = "bdt_" + "a" * 64
PIN = hashlib.sha256(b"paired").hexdigest()
HELLO = {"type": "hello", "protocol": 1, "server": "nas", "role": "guest", "high_water": 0}


class Endpoint:
    def __init__(self, hello=HELLO, reply=None):
        self.reader = asyncio.StreamReader()
        for frame in (hello, reply):
            if frame is not None:
                self.reader.feed_data(botd.encode_frame(frame))
        self.reader.feed_eof()
        self.sent = []
        self.closed = False
        self.dials = 0

    async def dial(self, host, port, **options):
        self.dials += 1
        assert (host, port) == ("localhost", 4333)
        assert options["ssl"].minimum_version == ssl.TLSVersion.TLSv1_3
        return self.reader, self

    def get_extra_info(self, key):
        assert key == "ssl_object"
        return self

    def getpeercert(self, binary_form):
        assert binary_form
        return b"paired"

    def write(self, data):
        self.sent.append(json.loads(data[4:]))

    async def drain(self):
        pass

    def close(self):
        self.closed = True


def client(monkeypatch, endpoint, pin=PIN):
    monkeypatch.setattr(asyncio, "open_connection", endpoint.dial)
    return botd.Guest("nas", "localhost", 4333, fingerprint=pin, token=TOKEN)


async def test_pin_precedes_every_secret(monkeypatch):
    peer = Endpoint()
    guest = client(monkeypatch, peer, "0" * 64)
    assert TOKEN not in repr(guest)
    with pytest.raises(botd.BotdError) as exc:
        await guest.propose_task(COMMAND, BOT, "private")
    assert exc.value.code == "unauthenticated"
    assert peer.closed and not peer.sent


@pytest.mark.parametrize("change", [{"server": "other"}, {"role": "operator"}, {"protocol": True}, {"high_water": 1}])
async def test_unexpected_hello_never_receives_prompt(monkeypatch, change):
    peer = Endpoint(HELLO | change)
    with pytest.raises(botd.BotdError) as exc:
        await client(monkeypatch, peer).propose_task(COMMAND, BOT, "private")
    assert exc.value.code == "unauthenticated"
    assert peer.closed and [f["type"] for f in peer.sent] == ["hello"]


@pytest.mark.parametrize("prompt", [" ", "a" * 4097, "🙂" * 1025, "a\rb", "\x7f", "\ud800"])
async def test_invalid_proposals_never_dial(monkeypatch, prompt):
    peer = Endpoint()
    guest = client(monkeypatch, peer)
    for args in ((COMMAND, BOT, prompt), (BOT, BOT, "x"), ("bad", BOT, "x")):
        with pytest.raises(botd.BotdError) as exc:
            await guest.propose_task(*args)
        assert exc.value.code == "malformed"
    assert peer.dials == 0


async def test_lost_acknowledgement_never_replays(monkeypatch):
    peer = Endpoint()
    with pytest.raises(botd.BotdError) as exc:
        await client(monkeypatch, peer).propose_task(COMMAND, BOT, "🙂" * 1024)
    assert exc.value.code == "outcome_unknown" and exc.value.command_id == COMMAND
    assert peer.dials == 1 and peer.closed and len(peer.sent) == 2
    assert peer.sent[1]["body"] == {"method": "propose_task", "command": COMMAND, "bot": BOT, "prompt": "🙂" * 1024}


@pytest.mark.parametrize(
    "change", [{"command": BOT}, {"bot": COMMAND}, {"answer": "\0"}, {"answer": "é" * 4097}, {"private": 1}]
)
async def test_unbound_or_unexpected_answers_are_not_returned(monkeypatch, change):
    body = {"kind": "proposal_answer", "bot": BOT, "command": COMMAND, "answer": "private"}
    peer = Endpoint(reply={"type": "response", "id": 1, "body": body | change})
    with pytest.raises(botd.BotdError) as exc:
        await client(monkeypatch, peer).read_proposal_answer(COMMAND, BOT)
    assert exc.value.code == "outcome_unknown" and "private" not in str(exc.value)


async def test_guest_cannot_receive_a_standing_thread(monkeypatch):
    entry = {"id": BOT, "name": "chief", "standing_thread": COMMAND}
    peer = Endpoint(reply={"type": "response", "id": 1, "body": {"kind": "contacts", "entries": [entry]}})
    with pytest.raises(botd.BotdError) as exc:
        await client(monkeypatch, peer).contact_directory()
    assert exc.value.code == "malformed"


async def test_exact_receipt_and_released_text(monkeypatch):
    receipt = {"kind": "proposal_received", "command": COMMAND}
    peer = Endpoint(reply={"type": "response", "id": 1, "body": receipt})
    await client(monkeypatch, peer).propose_task(COMMAND, BOT, "  original\n")
    assert peer.closed and peer.sent[1]["body"]["prompt"] == "  original\n"
    body = {"kind": "proposal_answer", "bot": BOT, "command": COMMAND, "answer": "\texact\n"}
    peer = Endpoint(reply={"type": "response", "id": 1, "body": body})
    assert await client(monkeypatch, peer).read_proposal_answer(COMMAND, BOT) == "\texact\n"
    assert peer.closed and peer.sent[1]["body"] == {"method": "read_proposal_answer", "command": COMMAND, "bot": BOT}


async def test_cancellation_closes_inflight_submission(monkeypatch):
    peer = Endpoint()
    peer.reader = asyncio.StreamReader()
    peer.reader.feed_data(botd.encode_frame(HELLO))
    task = asyncio.create_task(client(monkeypatch, peer).propose_task(COMMAND, BOT, "private"))
    async with asyncio.timeout(1):
        while len(peer.sent) < 2:
            await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert peer.closed and peer.dials == 1
