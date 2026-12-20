import "./agui-validation.js";
import { EventSchemas, ToolSchema } from "@ag-ui/core/schemas";
import { EventSourceParserStream } from "eventsource-parser/stream";

export const frontendOffers = tools => tools.map(tool => ToolSchema.parse(tool));

export class InvalidEvent extends Error {}

export async function* readEvents(body) {
  // WebKit supports stream readers before ReadableStream async iteration.
  const reader = body.pipeThrough(new TextDecoderStream())
    .pipeThrough(new EventSourceParserStream({ onError: "terminate" })).getReader();
  try {
    while (true) {
      const { done, value: frame } = await reader.read();
      if (done) return;
      try {
        if (!/^[1-9][0-9]*$/.test(frame.id ?? "")) throw new Error("Missing outbox sequence");
        yield { id: frame.id, event: EventSchemas.parse(JSON.parse(frame.data)) };
      } catch (cause) {
        throw new InvalidEvent("Invalid AG-UI event", { cause });
      }
    }
  } finally {
    // Early exit must stop the fetch. A stream that already failed keeps its original error.
    await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}
