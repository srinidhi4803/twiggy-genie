export interface SseFrame {
  id: string;
  event: string;
  data: string;
}

const MAX_FRAME_SIZE = 512 * 1024;

export class SseParser {
  private buffer = "";

  push(chunk: string): SseFrame[] {
    this.buffer += chunk;

    const frames: SseFrame[] = [];

    while (true) {
      const separator = /\r?\n\r?\n/.exec(this.buffer);

      if (!separator) break;

      const block = this.buffer.slice(0, separator.index);

      this.buffer = this.buffer.slice(
        separator.index + separator[0].length,
      );

      if (block.length > MAX_FRAME_SIZE) {
        throw new Error("SSE frame exceeds permitted size");
      }

      let id = "";
      let event = "message";
      const data: string[] = [];

      for (const line of block.split(/\r?\n/)) {
        if (line.startsWith(":")) continue;

        const colon = line.indexOf(":");
        const field = colon < 0 ? line : line.slice(0, colon);

        let value = colon < 0 ? "" : line.slice(colon + 1);

        if (value.startsWith(" ")) {
          value = value.slice(1);
        }

        if (field === "id") id = value;
        if (field === "event") event = value;
        if (field === "data") data.push(value);
      }

      if (data.length > 0) {
        frames.push({
          id,
          event,
          data: data.join("\n"),
        });
      }
    }

    if (this.buffer.length > MAX_FRAME_SIZE) {
      throw new Error("Incomplete SSE frame exceeds permitted size");
    }

    return frames;
  }

  hasIncompleteFrame() {
    return this.buffer.trim().length > 0;
  }
}
