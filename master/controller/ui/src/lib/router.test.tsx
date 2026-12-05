import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { Link, MemoryRouter, Outlet, Route, Routes } from "react-router-dom";

// Mirrors the shape of the route tree in main.tsx: a layout, nested children and a splat not-found route.
const renderAt = (entry: string, basename = "/app") =>
  renderToStaticMarkup(
    <MemoryRouter basename={basename} initialEntries={[entry]}>
      <Routes>
        <Route path="/" element={<div id="shell"><Outlet /></div>}>
          <Route index element={<p>now-page</p>} />
          <Route path="work" element={<p>work-page</p>} />
          <Route path="work/:root" element={<p>work-detail</p>} />
          <Route path="*" element={<p>Page not found</p>} />
        </Route>
      </Routes>
    </MemoryRouter>,
  );

describe("router", () => {
  it("test_nested_route_when_matched_renders_inside_layout", () => {
    const html = renderAt("/app/work");
    expect(html).toBe('<div id="shell"><p>work-page</p></div>');
  });

  it("test_nested_route_with_param_when_matched_renders_child", () => {
    expect(renderAt("/app/work/abc")).toContain("work-detail");
  });

  it("test_index_route_when_at_basename_root_renders_index", () => {
    expect(renderAt("/app")).toContain("now-page");
  });

  it("test_splat_route_when_path_unknown_renders_not_found", () => {
    expect(renderAt("/app/no/such/page")).toContain("Page not found");
  });

  it("test_link_when_under_basename_resolves_with_app_prefix", () => {
    const html = renderToStaticMarkup(
      <MemoryRouter basename="/app" initialEntries={["/app/work"]}>
        <Link to="/plan">plan</Link>
      </MemoryRouter>,
    );
    expect(html).toContain('href="/app/plan"');
  });
});
