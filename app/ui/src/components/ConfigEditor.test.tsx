import { fireEvent, render, screen } from "@testing-library/react";
import { expect, test, vi } from "vitest";
import { fieldErrors, SchemaForm } from "./ConfigEditor";

const schema = {
  type: "object",
  required: ["version", "providers"],
  properties: {
    version: { type: "integer", title: "Version" },
    k: { type: "integer", default: 3 },
    allowed: {
      type: "object",
      propertyNames: { enum: ["cpu_stress", "net_delay"] },
      additionalProperties: { type: "array", items: { type: "string", enum: ["restart_pod", "scale_up"] } },
    },
    providers: { type: "object", additionalProperties: { $ref: "#/$defs/LLM" } },
  },
  $defs: {
    LLM: {
      type: "object",
      required: ["model", "temperature"],
      properties: { model: { type: "string" }, temperature: { anyOf: [{ type: "number" }, { type: "null" }] }, options: { type: "object", additionalProperties: true } },
    },
  },
};

test("schema form edits scalars, enum arrays and $ref maps, and shows server errors by path", () => {
  const onChange = vi.fn();
  const value = { version: 1, allowed: { net_delay: ["restart_pod"] }, providers: { claude: { model: "m", temperature: null } } };
  const errors = fieldErrors([{ loc: ["providers", "claude", "model"], msg: "Field required" }]);
  render(<SchemaForm schema={schema} value={value} onChange={onChange} errors={errors} noSecrets />);

  fireEvent.change(screen.getByPlaceholderText("default 3"), { target: { value: "2" } });
  expect(onChange).toHaveBeenLastCalledWith({ ...value, k: 2 });

  const scaleUp = screen.getAllByLabelText("scale_up");
  fireEvent.click(scaleUp[1]); // net_delay row
  expect(onChange).toHaveBeenLastCalledWith({ ...value, allowed: { net_delay: ["restart_pod", "scale_up"] } });

  expect(screen.getByText("Field required")).toBeInTheDocument();

  fireEvent.change(screen.getByPlaceholderText("new key"), { target: { value: "api_key" } });
  fireEvent.click(screen.getByRole("button", { name: "add" }));
  expect(screen.getByText(/credential-like keys are not allowed/)).toBeInTheDocument();
});
