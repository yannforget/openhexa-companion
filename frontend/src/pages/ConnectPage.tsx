import { Plus, Trash2 } from "lucide-react";
import { type FormEvent, useEffect, useRef, useState } from "react";
import { flushSync } from "react-dom";
import { Layout } from "@/components/Layout";
import { AccessTokensLink } from "@/components/WorkspaceTokenForm";
import { Alert, Badge, FormError } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input, Label } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  ApiError,
  type ConnectRequestData,
  type ConnectWorkspaceInput,
  type PresetId,
  fetchConnectRequest,
  submitConnect,
} from "@/lib/api";
import { DEFAULT_STORAGE_HOST, parseWorkspaceSlug } from "@/lib/utils";

interface WorkspaceRow {
  slug: string;
  token: string;
  preset: PresetId;
}

interface SavedSelection {
  slug: string;
  name: string;
  token_rejected: boolean;
  /** Replacement for a rejected token. */
  token: string;
  selected: boolean;
  preset: PresetId;
}

export function ConnectPage() {
  const requestId = new URLSearchParams(window.location.search).get("request") ?? "";
  const [data, setData] = useState<ConnectRequestData | null>(null);
  const [saved, setSaved] = useState<SavedSelection[]>([]);
  const [rows, setRows] = useState<WorkspaceRow[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [formError, setFormError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const addButtonRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (!requestId) {
      setError("This link is incomplete. Go back to your client and connect again.");
      setLoading(false);
      return;
    }
    fetchConnectRequest(requestId)
      .then((loaded) => {
        setData(loaded);
        const savedList = loaded.saved_workspaces.map((ws) => ({
          slug: ws.slug,
          name: ws.name,
          token_rejected: ws.token_rejected,
          token: "",
          selected: false,
          preset: loaded.default_preset,
        }));
        setSaved(savedList);
        setRows(
          savedList.length > 0 ? [] : [{ slug: "", token: "", preset: loaded.default_preset }],
        );
      })
      .catch((err) => {
        setError(err instanceof ApiError ? err.message : "Could not load the connection request.");
      })
      .finally(() => setLoading(false));
  }, [requestId]);

  async function handleConnect(event: FormEvent) {
    event.preventDefault();
    if (!data) return;
    setFormError(null);
    setSubmitting(true);
    try {
      const workspaces: ConnectWorkspaceInput[] = [
        ...saved
          .filter((ws) => ws.selected)
          .map((ws) =>
            ws.token_rejected
              ? { slug: ws.slug, token: ws.token.trim(), preset: ws.preset }
              : { slug: ws.slug, reuse: true as const, preset: ws.preset },
          ),
        ...rows.map((row) => ({ ...row, slug: parseWorkspaceSlug(row.slug) })),
      ];
      const result = await submitConnect({
        request: data.request_id,
        action: "connect",
        workspaces,
      });
      window.location.assign(result.redirect_url);
    } catch (err) {
      setFormError(err instanceof ApiError ? err.message : "Could not connect workspaces.");
      setSubmitting(false);
    }
  }

  async function handleCancel() {
    if (!data) return;
    setFormError(null);
    setSubmitting(true);
    try {
      const result = await submitConnect({ request: data.request_id, action: "cancel" });
      window.location.assign(result.redirect_url);
    } catch (err) {
      setFormError(err instanceof ApiError ? err.message : "Could not cancel the request.");
      setSubmitting(false);
    }
  }

  function updateSaved(slug: string, patch: Partial<SavedSelection>) {
    setSaved((prev) => prev.map((ws) => (ws.slug === slug ? { ...ws, ...patch } : ws)));
  }

  function updateRow(index: number, patch: Partial<WorkspaceRow>) {
    setRows((prev) => prev.map((row, i) => (i === index ? { ...row, ...patch } : row)));
  }

  function addRow() {
    if (!data) return;
    // Render the new row now, to move focus to its first field.
    flushSync(() =>
      setRows((prev) => [...prev, { slug: "", token: "", preset: data.default_preset }]),
    );
    document.getElementById(`slug-${rows.length}`)?.focus();
  }

  function removeRow(index: number) {
    setRows((prev) => (saved.length > 0 || prev.length > 1 ? prev.filter((_, i) => i !== index) : prev));
    addButtonRef.current?.focus();
  }

  // Workspaces with a rejected token need a new one first, so "Select all" leaves them out.
  const usable = saved.filter((ws) => !ws.token_rejected);
  const allSelected = usable.every((ws) => ws.selected);

  function toggleAll() {
    setSaved((prev) =>
      prev.map((ws) => (ws.token_rejected ? ws : { ...ws, selected: !allSelected })),
    );
  }

  const hasSelection = saved.some((ws) => ws.selected) || rows.length > 0;

  return (
    <Layout title="Connect to OpenHEXA">
      {loading && <p className="text-sm text-muted-foreground">Loading connection request…</p>}

      {error && <Alert>{error}</Alert>}

      {data && (
        <>
          <p className="text-sm text-muted-foreground">
            <strong className="text-foreground">{data.client_name}</strong> is asking for access to
            your OpenHEXA workspaces on{" "}
            <strong className="text-foreground">{data.openhexa_host}</strong>. Once connected, you will be
            sent back to{" "}
            <code className="text-xs font-semibold text-foreground">{data.redirect_host}</code>.
          </p>

          <Card>
            <CardHeader>
              <CardTitle>Workspaces and permissions</CardTitle>
              <CardDescription>
                {saved.length > 0 ? (
                  <>
                    Signed in as <strong className="text-foreground">{data.session?.user_email}</strong>.
                    Select the workspaces you want to share with this client, or add another one with its
                    token, which you can find in OpenHEXA under{" "}
                    <AccessTokensLink openhexaUrl={data.openhexa_url} />.
                  </>
                ) : (
                  <>
                    Enter the slug or address of each workspace you want to share and its token, which you
                    can find in OpenHEXA under{" "}
                    <AccessTokensLink openhexaUrl={data.openhexa_url} />. You can change permissions or
                    revoke access later from your account page.
                  </>
                )}
              </CardDescription>
            </CardHeader>
            <CardContent>
              <form onSubmit={handleConnect} className="space-y-4">
                {saved.length > 0 && (
                  <div className="space-y-2">
                    {usable.length > 1 && (
                      <Button
                        type="button"
                        variant="link"
                        size="sm"
                        className="px-0"
                        onClick={toggleAll}
                      >
                        {allSelected ? "Deselect all" : "Select all"}
                      </Button>
                    )}
                    {saved.map((ws) => (
                      <div
                        key={ws.slug}
                        className="space-y-3 rounded-md border border-border p-3"
                      >
                        <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
                          <label className="flex min-w-0 cursor-pointer items-center gap-3">
                            <input
                              type="checkbox"
                              checked={ws.selected}
                              onChange={(e) => updateSaved(ws.slug, { selected: e.target.checked })}
                              className="h-4 w-4 shrink-0 accent-primary"
                            />
                            <div className="min-w-0">
                              <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                                <span className="text-sm font-medium text-foreground">{ws.name}</span>
                                {ws.token_rejected && (
                                  <Badge variant="destructive">Token rejected</Badge>
                                )}
                              </div>
                              <code className="text-xs wrap-anywhere text-muted-foreground">{ws.slug}</code>
                            </div>
                          </label>
                          <div className="shrink-0 sm:w-40">
                            <Select
                              value={ws.preset}
                              disabled={!ws.selected}
                              onValueChange={(value) =>
                                updateSaved(ws.slug, { preset: value as PresetId })
                              }
                            >
                              <SelectTrigger aria-label={`Permission for ${ws.name}`}>
                                <SelectValue />
                              </SelectTrigger>
                              <SelectContent>
                                {data.presets.map((preset) => (
                                  <SelectItem key={preset.id} value={preset.id}>
                                    {preset.label}
                                  </SelectItem>
                                ))}
                              </SelectContent>
                            </Select>
                          </div>
                        </div>
                        {ws.token_rejected && ws.selected && (
                          <div className="space-y-1">
                            <Label htmlFor={`new-token-${ws.slug}`}>New token</Label>
                            <Input
                              id={`new-token-${ws.slug}`}
                              type="password"
                              placeholder="Paste token"
                              autoComplete="off"
                              required
                              value={ws.token}
                              onChange={(e) => updateSaved(ws.slug, { token: e.target.value })}
                            />
                          </div>
                        )}
                        {ws.token_rejected && !ws.selected && (
                          <p className="text-xs text-muted-foreground">
                            OpenHEXA no longer accepts this token. Select the workspace to enter a
                            new one.
                          </p>
                        )}
                      </div>
                    ))}
                  </div>
                )}

                {rows.length > 0 && (
                  <div className="space-y-3">
                    {rows.map((row, index) => (
                      <div
                        key={index}
                        className="grid gap-3 rounded-md border border-border p-3 sm:grid-cols-[1fr_1fr_10rem_auto] sm:items-end"
                      >
                        <div className="space-y-1">
                          <Label htmlFor={`slug-${index}`}>Workspace slug or address</Label>
                          <Input
                            id={`slug-${index}`}
                            placeholder="e.g. malaria-surveillance"
                            autoComplete="off"
                            required
                            value={row.slug}
                            onChange={(e) => updateRow(index, { slug: e.target.value })}
                          />
                        </div>
                        <div className="space-y-1">
                          <Label htmlFor={`token-${index}`}>Workspace token</Label>
                          <Input
                            id={`token-${index}`}
                            type="password"
                            placeholder="Paste token"
                            autoComplete="off"
                            required
                            value={row.token}
                            onChange={(e) => updateRow(index, { token: e.target.value })}
                          />
                        </div>
                        <div className="space-y-1">
                          <Label htmlFor={`preset-${index}`}>Permission</Label>
                          {/* Radix adds a hidden select, which `space-y` would count as a sibling. */}
                          <div>
                            <Select
                              value={row.preset}
                              onValueChange={(value) =>
                                updateRow(index, { preset: value as PresetId })
                              }
                            >
                              <SelectTrigger
                                id={`preset-${index}`}
                                aria-label={`Permission for ${row.slug || `workspace ${index + 1}`}`}
                              >
                                <SelectValue />
                              </SelectTrigger>
                              <SelectContent>
                                {data.presets.map((preset) => (
                                  <SelectItem key={preset.id} value={preset.id}>
                                    {preset.label}
                                  </SelectItem>
                                ))}
                              </SelectContent>
                            </Select>
                          </div>
                        </div>
                        {(saved.length > 0 || rows.length > 1) && (
                          <Button
                            type="button"
                            variant="ghost"
                            size="icon"
                            aria-label={`Remove ${row.slug || `workspace ${index + 1}`}`}
                            onClick={() => removeRow(index)}
                          >
                            <Trash2 className="h-4 w-4 text-muted-foreground" />
                          </Button>
                        )}
                      </div>
                    ))}
                  </div>
                )}

                <Button type="button" variant="link" size="sm" className="px-0" ref={addButtonRef} onClick={addRow}>
                  <Plus className="h-4 w-4" />
                  Add another workspace
                </Button>

                <dl className="grid gap-2 rounded-md bg-muted/70 p-3 text-xs sm:grid-cols-2">
                  {data.presets.map((preset) => (
                    <div key={preset.id}>
                      <dt className="font-semibold text-foreground">{preset.label}</dt>
                      <dd className="mt-0.5 text-muted-foreground">{preset.description}</dd>
                    </div>
                  ))}
                </dl>

                {formError && <FormError>{formError}</FormError>}

                <div className="flex flex-wrap items-center justify-end gap-2 pt-2">
                  {!hasSelection && (
                    <p className="mr-auto w-full text-xs text-muted-foreground sm:w-auto">
                      Select at least one workspace to connect.
                    </p>
                  )}
                  <Button
                    type="button"
                    variant="outline"
                    disabled={submitting}
                    onClick={handleCancel}
                  >
                    Cancel
                  </Button>
                  <Button type="submit" disabled={submitting || !hasSelection}>
                    {submitting ? "Connecting…" : "Connect"}
                  </Button>
                </div>
              </form>
            </CardContent>
          </Card>

          <p className="text-xs text-muted-foreground">
            Your workspace tokens are stored encrypted on this server and are never shared with the client.
          </p>

          {!isLocalClient(data.redirect_host) && (
            <p className="text-xs text-muted-foreground">
              If this client runs code in a cloud sandbox, allow the sandbox to connect to{" "}
              <code className="text-foreground">{window.location.hostname}</code> and{" "}
              <code className="text-foreground">{DEFAULT_STORAGE_HOST}</code>. These hosts are also
              listed on your{" "}
              <a href="/account" target="_blank" className="text-primary underline underline-offset-4">
                account page
              </a>
              .
            </p>
          )}
        </>
      )}
    </Layout>
  );
}

/** Whether the client runs on the user's own computer, outside any cloud sandbox. */
function isLocalClient(redirectHost: string): boolean {
  // Native apps can use a redirect scheme without a host.
  if (!redirectHost) return true;
  const { hostname } = new URL(`http://${redirectHost}`);
  return (
    ["localhost", "127.0.0.1", "[::1]"].includes(hostname) ||
    // `hexa auth login --no-browser` returns to Companion's own `/cli/callback` page.
    redirectHost === window.location.host
  );
}
