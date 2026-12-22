# Building and publishing static webapps

Read this before building, previewing, or publishing a static webapp. Full guide (with
the fields each scope allows and example apps):
<https://docs.openhexa.com/static-webapps/>.

A static webapp is a directory of HTML, CSS, and JavaScript with `index.html` at its
root (typically a build output such as `dist/`). There is no server-side code and no
SPA fallback route, so use hash routing if the app has multiple views.

## Reading OpenHEXA data

- Call `fetch("/graphql/", { method: "POST", ... })` on the app's own origin. OpenHEXA
  answers as the signed-in viewer, limited to the app's scopes. Never put tokens or
  `Authorization` headers in client code.
- Set scopes with `--scope` on `hexa webapps create` (or in OpenHEXA's UI), granting
  only what the app needs; ask the user before adding `*_write` or `pipelines_run`. Any
  query selecting a field outside the app's scopes fails with 403 naming the field.
- **Public webapps** can read only public saved queries and workspace files under
  `public/` (never datasets directly). Public files are served via
  `prepareObjectDownload` with `objectKey: "public/..."` once an admin enables public
  files (`hexa workspace show` reports whether they are enabled). Upload with
  `hexa files upload FILE --to public/...` only after asking, and never put sensitive
  data there.
- **Database and datasets:** query the database only through saved queries
  (`executeSavedQuery`), never raw SQL. Read dataset files by fetching their signed
  `downloadUrl` without credentials.
- Read `window.OPENHEXA` (`workspaceSlug`, `webappSlug`) rather than hardcoding slugs.
- OpenHEXA serves static webapps with `Referrer-Policy: no-referrer`, so external
  services that require a `Referer` header (such as `tile.openstreetmap.org`) return
  403. For maps, use referrerless vector tiles such as OpenFreeMap with MapLibre GL.

## Developing and previewing locally

Use a bundler such as Vite with `base: "./"` so asset paths work both locally and on
the webapp's OpenHEXA subdomain.

To preview locally without an OpenHEXA browser login, configure Vite's dev server to
inject `window.OPENHEXA`, set `Referrer-Policy: no-referrer`, and proxy `/graphql/`
using `OPENHEXA_URL`, `OPENHEXA_WORKSPACE`, and `OPENHEXA_TOKEN` (from either `.env` or
exported shell variables from an MCP CLI session):

```js
// vite.config.js: set envDir to the directory holding .env if using .env.
import { defineConfig, loadEnv } from "vite";

export default defineConfig(({ mode }) => {
  // "" loads non-VITE_ variables in Node only; VITE_* would expose secrets in the bundle.
  const env = { ...loadEnv(mode, "..", ""), ...process.env };
  const context = {
    workspaceSlug: env.OPENHEXA_WORKSPACE,
    webappSlug: "local-dev",
    isPublic: false,
    url: env.OPENHEXA_URL,
  };
  return {
    base: "./",
    plugins: [
      {
        name: "openhexa-context",
        transformIndexHtml(html, ctx) {
          if (!ctx.server) return html;
          return html.replace(
            "<head>",
            `<head><script>window.OPENHEXA=Object.freeze(${JSON.stringify(context)});</script>`,
          );
        },
      },
    ],
    server: {
      headers: { "Referrer-Policy": "no-referrer" },
      proxy: {
        "/graphql/": {
          target: env.OPENHEXA_URL,
          changeOrigin: true,
          headers: { Authorization: `Bearer ${env.OPENHEXA_TOKEN}` },
        },
      },
    },
  };
});
```

- Leave OpenHEXA's `dev.js` script out when using this proxy, since on `localhost` it
  intercepts `fetch("/graphql/")` and waits for a manual login click. (If a signed-in
  person wants to test an existing webapp in their own browser with real scope checks,
  include `<script src="OPENHEXA_URL/webapps/dev.js" data-workspace-slug="WORKSPACE" data-webapp-slug="WEBAPP"></script>`
  without the proxy; it is inert outside `localhost` and `file://`.)
- Neither OpenHEXA's `/graphql/` nor Companion's GraphQL proxy enforces webapp
  `--scope` during local dev, so verify query entry points against the scope table in
  OpenHEXA's docs. Note that a read-only Companion session blocks write mutations,
  whereas a direct workspace token or write session forwards them to the real workspace.

Before publishing, open the running dev server in a browser (for example with
`agent-browser` or Playwright) to check for console/network errors and verify that real
data, charts, and maps render cleanly. Private webapps redirect unauthenticated browsers
to OpenHEXA's login page once deployed, so local preview is where you can actually
inspect the rendered app.

## Publishing

Check whether the repository already deploys this webapp through CI (for example a
workflow in `.github/workflows/` running `hexa webapps publish`). Because OpenHEXA only
stores the built output (`dist/`) and not the source code, CI-managed repos should
normally deploy via Git commits or PRs rather than running `hexa webapps publish` from
a local working tree, unless the user asks for a manual publish.

When publishing directly, build first (`npm run build`) and pass only the build output
directory (such as `dist/`) to `hexa webapps create` or `hexa webapps publish`, without
source maps, `.env` files, or session tokens (the Companion proxy rejects publishes
whose files contain session tokens). Both commands upload the directory except hidden
files, `node_modules`, and `__pycache__`, and the new version goes live immediately.

If setting up a CI workflow, create the webapp once by hand first (with its scopes and
visibility) so CI can target its fixed slug with `hexa webapps publish`.
