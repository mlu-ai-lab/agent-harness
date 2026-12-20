import { frontendOffers } from "./agui.js";

const target = { type: "string" };
const targetId = /^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$/;
const schema = (properties, required = []) => ({
  type: "object", properties, required, additionalProperties: false,
});

export const componentToolOffers = frontendOffers([
  {
    name: "snapshot",
    description: "Describe registered report controls and their current values.",
    parameters: schema({}),
  },
  {
    name: "act",
    description: "Click, type or choose on a registered report control.",
    parameters: schema({
      target,
      operation: { enum: ["click", "type", "choose"] },
      value: { type: "string", maxLength: 300 },
    }, ["target", "operation"]),
  },
  {
    name: "query",
    description: "Read a registered report control by its target ID.",
    parameters: schema({ target }, ["target"]),
  },
]);

export function componentTools(controls) {
  const byId = new Map(controls.map(control => [control.id, control]));
  const describe = ({ id, label, operation, choices, read }) => ({
    target: id, label, operation, choices, value: read(),
  });

  return {
    execute(name, args) {
      if (name === "snapshot") return { components: [...byId.values()].map(describe) };
      if (typeof args.target !== "string" || !targetId.test(args.target)) {
        return { error: "invalid_target", target: args.target };
      }
      const control = byId.get(args.target);
      if (!control) return { error: "stale_target", target: args.target };
      if (name === "query") return describe(control);
      if (name !== "act" || control.operation !== args.operation) {
        return { error: "invalid_operation", target: args.target };
      }
      if ((control.choices && !control.choices.includes(args.value)) ||
          (control.operation === "type" && (typeof args.value !== "string" || args.value.length > 300))) {
        return { error: "invalid_value", target: args.target };
      }
      control.write(args.value);
      return describe(control);
    },
  };
}
