"use client";

import { useEffect, useRef, useState } from "react";

export function readCard(event, run) {
  if (event.type !== "CUSTOM" || event.name !== "a2ui" || !Array.isArray(event.value)) return;
  const messages = event.value;
  const surface = messages[0]?.createSurface?.surfaceId;
  const request = messages[1]?.updateDataModel?.value?.request;
  if (typeof surface !== "string" || !request) return;

  const id = request.question_id ?? request.approval_id;
  if (typeof id !== "string" || surface !== `${run}/${id}`) return;
  const label = request.text ?? `Approve ${request.tool?.replaceAll("_", " ")}?`;
  return { id, surface, label, messages };
}

export function Card({ card, disabled, onAction }) {
  const host = useRef(null);
  const [error, setError] = useState(false);

  useEffect(() => {
    const container = host.current;
    let disposed = false;
    let processor;

    async function mount() {
      const [{ A2uiSurface, basicCatalog }, { MessageProcessor }] = await Promise.all([
        import("@a2ui/lit/v0_9"),
        import("@a2ui/web_core/v0_9"),
      ]);
      if (disposed) return;

      processor = new MessageProcessor([basicCatalog], action => {
        if (!disposed && action.surfaceId === card.surface) {
          return onAction({ version: "v0.9", action });
        }
      });
      processor.processMessages(card.messages);
      const surface = processor.getSurfaces().get(card.surface);
      if (!surface) throw new Error("Missing A2UI surface");
      const element = new A2uiSurface();
      element.surface = surface;
      container.append(element);
    }

    mount().catch(() => {
      if (!disposed) setError(true);
    });
    return () => {
      disposed = true;
      container.replaceChildren();
      processor?.dispose();
    };
  }, [card, onAction]);

  return (
    <section className="run-card" role="group" aria-label={card.label} inert={disabled}>
      <div ref={host} />
      {error && <p role="alert">Could not display this card.</p>}
    </section>
  );
}
