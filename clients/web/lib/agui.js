import { EventSchemas } from "@ag-ui/core/schemas";
import { EventSourceParserStream } from "eventsource-parser/stream";

export class InvalidEvent extends Error {}

export async function* readEvents(body) {
  const frames = body.pipeThrough(new TextDecoderStream())
    .pipeThrough(new EventSourceParserStream({ onError: "terminate" }));
  for await (const frame of frames) {
    try {
      if (!/^[1-9][0-9]*$/.test(frame.id ?? "")) throw new Error("Missing outbox sequence");
      yield { id: frame.id, event: EventSchemas.parse(JSON.parse(frame.data)) };
    } catch (cause) {
      throw new InvalidEvent("Invalid AG-UI event", { cause });
    }
  }
}
