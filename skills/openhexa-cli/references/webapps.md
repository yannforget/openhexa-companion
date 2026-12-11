# Static webapps

Read this before building or publishing a webapp. The full guide, with the fields each
scope allows and example apps, is at <https://docs.openhexa.com/static-webapps/>.

A static webapp is a directory of HTML, CSS and JavaScript with `index.html` at its
root, such as a build output. There is no server-side code, and no fallback route for
single-page apps: use hash routing.

## Reading OpenHEXA data

- The app calls `fetch("/graphql/", {method: "POST", ...})` on its own origin. OpenHEXA
  answers as the person viewing the app, limited to the app's scopes. Never put a token
  or an `Authorization` header in the app.
- Scopes are set with `--scope` on `hexa webapps create` or `update`. Grant only what the
  app needs; `*_write` and `pipelines_run` let it change data, so ask first. A query
  selecting any field outside the scopes is refused with a 403 that names the field.
- Public apps reach only what is public: the files in `public/` (below) and public saved
  queries. Datasets are not reachable from a public app. To show other workspace data
  publicly, produce it as a file in `public/`, for example from a pipeline.
- The database is reached only through saved queries (`executeSavedQuery`), never raw
  SQL. Dataset files are read by fetching the `downloadUrl` of a dataset version file,
  without credentials.
- **Public files.** Files in `public/` at the root of the workspace files are readable
  by anyone with their link, and by public apps through `prepareObjectDownload` with
  `objectKey: "public/..."`, which returns a `downloadUrl` for libraries that take a
  URL (parquet, pmtiles). Upload with `hexa files upload FILE --to public/...`. They are
  served only once an admin enables public files; `hexa workspace show` says whether
  they are. Never put sensitive data there, and ask before uploading.
- OpenHEXA sets `window.OPENHEXA` with `workspaceSlug` and `webappSlug`; read them rather
  than hard-coding slugs.
- OpenHEXA serves static webapps with `Referrer-Policy: no-referrer`. External services
  that require a `Referer` header, such as `tile.openstreetmap.org`, reject requests with
  403; for maps, use vector tiles that accept referrerless requests, such as OpenFreeMap
  with MapLibre GL.

## Developing locally

Use a bundler such as Vite (`npm`) rather than downloading scripts by hand, with
`base: "./"` so asset paths work locally and on the webapp's subdomain.

To test without an OpenHEXA browser login, let Vite's dev server inject `window.OPENHEXA`,
set `Referrer-Policy: no-referrer` and proxy `/graphql/` with the token from `.env`:

```js
// vite.config.js — set envDir to the directory holding .env (e.g. "." or "..").
import { defineConfig, loadEnv } from "vite";

export default defineConfig(({ mode }) => {
  // "" loads non-VITE_ variables in Node only; VITE_* would expose secrets in the bundle.
  const env = loadEnv(mode, "..", "");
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

- Leave `dev.js` out when using this proxy: on `localhost`, `dev.js` intercepts
  `fetch("/graphql/")` and waits for a manual login click.
- The main `/graphql/` endpoint doesn't enforce `--scope`, so check the scope table at
  <https://docs.openhexa.com/static-webapps/> before choosing query entry points. Because
  the proxy uses the real workspace token, write mutations change the real workspace.
- Alternatively, when a signed-in person is testing an existing webapp in their own
  browser and wants OpenHEXA to check its scopes, include
  `<script src="OPENHEXA_URL/webapps/dev.js" data-workspace-slug="WORKSPACE" data-webapp-slug="WEBAPP"></script>`
  without the proxy; it is inert outside `localhost` and `file://`.

Before creating or publishing, open the running dev server in a browser (with a tool such
as `agent-browser` when working unattended): check console and network errors, and inspect
a screenshot to confirm that real data loaded, maps and charts rendered, and the layout is
clear. Private webapps redirect unauthenticated browsers to OpenHEXA's login page once
deployed, so local preview is where an agent can inspect the rendered app.

## Publishing

Build first (`npm run build`) and pass only the build output directory (such as `dist/`)
to `hexa webapps create` or `hexa webapps publish`, without source maps or data viewers
shouldn't get. Both commands upload the whole directory except hidden files, `node_modules`
and `__pycache__`, and the new version is live at once (`hexa webapps update --version`
rolls back to an earlier one). Report what was verified locally separately from the
deployed URL.
