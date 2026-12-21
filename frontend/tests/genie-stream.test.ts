import assert from "node:assert/strict";
import test from "node:test";

import { SseParser } from "../src/lib/sse";
import {
  acceptSequence,
  decodeGenieEvent,
} from "../src/lib/genie-stream";

function eventFrame(sequence = 1) {
  return {
    id: String(sequence),
    event: "turn_started",
    data: JSON.stringify({
      sequence,
      event_type: "turn_started",
      payload: {},
      occurred_at: "2026-12-21T12:00:00Z",
    }),
  };
}

test("parses fragmented SSE across network chunks", () => {
  const parser = new SseParser();

  assert.deepEqual(parser.push("id: 1\nevent: turn_"), []);

  assert.deepEqual(
    parser.push('started\ndata: {"a":1}\n'),
    [],
  );

  const frames = parser.push("\n");

  assert.equal(frames.length, 1);
  assert.equal(frames[0].id, "1");
  assert.equal(frames[0].event, "turn_started");
  assert.equal(frames[0].data, '{"a":1}');
  assert.equal(parser.hasIncompleteFrame(), false);
});

test("accepts CRLF and ignores heartbeat comments", () => {
  const parser = new SseParser();

  const frames = parser.push(
    ": heartbeat\r\n\r\n" +
    "id: 2\r\nevent: example\r\ndata: first\r\n" +
    "data: second\r\n\r\n",
  );

  assert.equal(frames.length, 1);
  assert.equal(frames[0].data, "first\nsecond");
});

test("parses multiple events in one network chunk", () => {
  const parser = new SseParser();

  const frames = parser.push(
    "id: 1\ndata: one\n\nid: 2\ndata: two\n\n",
  );

  assert.deepEqual(
    frames.map((frame) => frame.id),
    ["1", "2"],
  );
});

test("detects an incomplete event", () => {
  const parser = new SseParser();

  parser.push("id: 1\ndata: unfinished");

  assert.equal(parser.hasIncompleteFrame(), true);
});

test("rejects oversized event frames", () => {
  const parser = new SseParser();

  assert.throws(
    () => parser.push("x".repeat(513 * 1024)),
  );
});

test("validates event type and sequence", () => {
  const event = decodeGenieEvent(eventFrame());

  assert.equal(event.sequence, 1);
  assert.equal(event.event_type, "turn_started");
});

test("rejects mismatched event IDs", () => {
  assert.throws(
    () => decodeGenieEvent({
      ...eventFrame(),
      id: "8",
    }),
  );
});

test("rejects malformed JSON", () => {
  assert.throws(
    () => decodeGenieEvent({
      ...eventFrame(),
      data: "{malformed",
    }),
  );
});

test("ignores duplicate events and detects missing events", () => {
  assert.equal(acceptSequence(5, 5), false);
  assert.equal(acceptSequence(5, 4), false);
  assert.equal(acceptSequence(5, 6), true);

  assert.throws(() => acceptSequence(5, 8));
});

test("handles server stream errors explicitly", () => {
  assert.throws(
    () => decodeGenieEvent({
      id: "",
      event: "stream_error",
      data: '{"code":"TOKEN_EXPIRED"}',
    }),
    { code: "TOKEN_EXPIRED" },
  );
});
