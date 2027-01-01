import { act } from "react";
import { createRoot } from "react-dom/client";

jest.mock("../components/Layout", () => ({ children, title }) => <main><h1>{title}</h1>{children}</main>);

import AutoOrderPerformance from "./AutoOrderPerformance";

globalThis.IS_REACT_ACT_ENVIRONMENT = true;

test("renders a private replay without any operational API call", async () => {
  const host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);
  await act(async () => root.render(<AutoOrderPerformance />));
  expect(host.textContent).toContain("Performance Auto-Order");
  const input = host.querySelector('input[type="file"]');
  const file = new File(["{}"], "replay.json", { type: "application/json" });
  Object.defineProperty(file, "text", { value: async () => JSON.stringify({
    kind: "auto_order_offline_replay_v1", baseline_target: 7,
    decision_at_rome: "2027-01-01T11:00:00+01:00", parity: { status: "NOT_VERIFIED" },
    scenarios: { "7": { rows: { P: { code: "P", quantity_2: 10,
      quantity_calculated: 20, quantity_orderable: 0, blockers: ["ND"] } } } },
  }) });
  await act(async () => {
    Object.defineProperty(input, "files", { configurable: true, value: [file] });
    input.dispatchEvent(new Event("change", { bubbles: true }));
  });
  expect(host.textContent).toContain("NOT_VERIFIED");
  expect(host.textContent).toContain("P10200ND");
  await act(async () => root.unmount());
  host.remove();
});
