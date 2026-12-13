import { renderToStaticMarkup } from "react-dom/server";
import { expect, it } from "vitest";
import { MarketSqlTrace } from "../../src/features/chat/MarketSqlTrace";
import type { QuerySection } from "../../src/types/api";

const trace = {
  status: "COMPLETED", sql_origin: "model", raw_sql: "SELECT high FROM price_bars",
  executed_sql: "SELECT high FROM scoped_bars LIMIT 100", initial_sql: "not reviewed",
};
function render(sql_trace: Record<string, unknown>, service = "market") {
  return renderToStaticMarkup(<MarketSqlTrace section={{ service, sql_trace } as QuerySection} />);
}
it("distinguishes reviewed SQL and executed SQL and hides the initial draft", () => {
  const html = render(trace);
  expect(html).toContain(trace.raw_sql);
  expect(html).toContain(trace.executed_sql);
  expect(html).not.toContain(trace.initial_sql);
});
it("does not claim that failed or unrelated SQL ran", () => {
  expect(render({ ...trace, status: "FAILED" })).toBe("");
  expect(render(trace, "news")).toBe("");
  expect(render({})).toBe("");
});
it("renders scoped SQL as plain text without attributing it to the model", () => {
  const html = render({ ...trace, sql_origin: "scoped", executed_sql: "SELECT '<b>'" });
  expect(html).toContain("&lt;b&gt;");
  expect(html).not.toContain(trace.raw_sql);
});
