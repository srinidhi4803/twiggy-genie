import {
  ApiError,
  errorFromResponse,
} from "./api";

import {
  genieApi,
  turnPath,
} from "./genie-api";

import {
  eventSchema,
  type GenieEvent,
} from "./genie-contracts";

import {
  SseParser,
  type SseFrame,
} from "./sse";

const TERMINAL_EVENTS = new Set([
  "turn_completed",
  "turn_error",
  "turn_interrupted",
]);

class StreamDisconnected extends Error {}

export function decodeGenieEvent(frame: SseFrame): GenieEvent {
  let data: unknown;

  try {
    data = JSON.parse(frame.data);
  } catch {
    throw new ApiError(
      502,
      "INVALID_STREAM_EVENT",
      "An invalid event was received.",
    );
  }

  if (frame.event === "stream_error") {
    const error = data as { code?: string };

    throw new ApiError(
      409,
      error?.code ?? "STREAM_ERROR",
      "The event stream is unavailable. Refresh your session.",
    );
  }

  const parsed = eventSchema.safeParse(data);

  if (
    !parsed.success ||
    parsed.data.event_type !== frame.event ||
    String(parsed.data.sequence) !== frame.id
  ) {
    throw new ApiError(
      502,
      "INVALID_STREAM_EVENT",
      "The event stream failed validation.",
    );
  }

  return parsed.data;
}

export function acceptSequence(cursor: number, sequence: number) {
  if (sequence <= cursor) return false;

  if (sequence !== cursor + 1) {
    throw new StreamDisconnected("Missing event sequence");
  }

  return true;
}

function delay(milliseconds: number, signal?: AbortSignal) {
  return new Promise<void>((resolve, reject) => {
    if (signal?.aborted) {
      reject(signal.reason);
      return;
    }

    const abort = () => {
      clearTimeout(timer);
      reject(signal?.reason);
    };

    const timer = setTimeout(() => {
      signal?.removeEventListener("abort", abort);
      resolve();
    }, milliseconds);

    signal?.addEventListener("abort", abort, { once: true });
  });
}

interface StreamOptions {
  afterSequence?: number;
  signal?: AbortSignal;
  onEvent: (event: GenieEvent) => void;
}

export async function followTurn(
  conversationId: string,
  turnId: string,
  options: StreamOptions,
): Promise<number> {
  let cursor = options.afterSequence ?? 0;

  for (let attempt = 0; attempt < 4; attempt += 1) {
    options.signal?.throwIfAborted();

    try {
      const response = await fetch(
        `${turnPath(conversationId, turnId)}/events?after_sequence=${cursor}`,
        {
          credentials: "same-origin",
          cache: "no-store",
          signal: options.signal,
          headers: {
            Accept: "text/event-stream",
            "Last-Event-ID": String(cursor),
          },
        },
      );

      if (!response.ok) {
        throw errorFromResponse(
          response.status,
          await response.json().catch(() => null),
        );
      }

      if (
        !response.body ||
        !response.headers.get("content-type")?.includes("text/event-stream")
      ) {
        throw new StreamDisconnected("Expected event stream");
      }

      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      const parser = new SseParser();

      let received = 0;

      try {
        while (true) {
          const { value, done } = await reader.read();

          if (done) break;

          for (const frame of parser.push(
            decoder.decode(value, { stream: true }),
          )) {
            const event = decodeGenieEvent(frame);

            if (!acceptSequence(cursor, event.sequence)) {
              continue;
            }

            options.onEvent(event);

            cursor = event.sequence;
            received += 1;

            if (TERMINAL_EVENTS.has(event.event_type)) {
              return cursor;
            }
          }
        }

        if (parser.hasIncompleteFrame()) {
          throw new StreamDisconnected("Incomplete event stream");
        }
      } finally {
        await reader.cancel().catch(() => undefined);
        reader.releaseLock();
      }

      const turn = await genieApi.turn(
        conversationId,
        turnId,
        options.signal,
      );

      if (turn.status !== "RUNNING" && received === 0 && cursor > 0) {
        return cursor;
      }

      throw new StreamDisconnected("Event stream ended unexpectedly");

    } catch (error) {
      options.signal?.throwIfAborted();

      const retryable =
        error instanceof StreamDisconnected ||
        error instanceof TypeError ||
        (error instanceof ApiError &&
          [502, 503, 504].includes(error.status) &&
          error.code !== "INVALID_STREAM_EVENT");

      if (!retryable || attempt === 3) {
        throw error;
      }

      await delay(500 * 2 ** attempt, options.signal);
    }
  }

  return cursor;
}
