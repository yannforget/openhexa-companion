import { Plus, Trash2 } from "lucide-react";
import { type FormEvent, useEffect, useState } from "react";
import { Layout } from "@/components/Layout";
import { Alert } from "@/components/ui/badge";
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
  type PresetId,
  fetchConnectRequest,
  submitConnect,
} from "@/lib/api";

interface WorkspaceRow {
  slug: string;
  token: string;
  preset: PresetId;
}

export function ConnectPage() {
  const requestId = new URLSearchParams(window.location.search).get("request") ?? "";
  const [data, setData] = useState<ConnectRequestData | null>(null);
  const [rows, setRows] = useState<WorkspaceRow[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    if (!requestId) {
      setError("Missing connection request ID. Go back to your AI client and connect again.");
      setLoading(false);
      return;
    }
    fetchConnectRequest(requestId)
      .then((loaded) => {
        setData(loaded);
        setRows([{ slug: "", token: "", preset: loaded.default_preset }]);
      })
      .catch((err) => {
        setError(err instanceof ApiError ? err.message : "Failed to load connection request.");
      })
      .finally(() => setLoading(false));
  }, [requestId]);

  async function handleConnect(event: FormEvent) {
    event.preventDefault();
    if (!data) return;
    setError(null);
    setSubmitting(true);
    try {
      const result = await submitConnect({
        request: data.request_id,
        action: "connect",
        workspaces: rows,
      });
      window.location.assign(result.redirect_url);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not connect workspaces.");
      setSubmitting(false);
    }
  }

  async function handleCancel() {
    if (!data) return;
    setSubmitting(true);
    try {
      const result = await submitConnect({ request: data.request_id, action: "cancel" });
      window.location.assign(result.redirect_url);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not cancel request.");
      setSubmitting(false);
    }
  }

  function updateRow(index: number, patch: Partial<WorkspaceRow>) {
    setRows((prev) => prev.map((row, i) => (i === index ? { ...row, ...patch } : row)));
  }

  function addRow() {
    if (!data) return;
    setRows((prev) => [...prev, { slug: "", token: "", preset: data.default_preset }]);
  }

  function removeRow(index: number) {
    setRows((prev) => (prev.length > 1 ? prev.filter((_, i) => i !== index) : prev));
  }

  return (
    <Layout title="Connect to OpenHEXA">
      {loading && <p className="text-sm text-muted-foreground">Loading connection request…</p>}

      {error && <Alert>{error}</Alert>}

      {data && (
        <>
          <p className="text-sm text-muted-foreground">
            <strong className="text-foreground">{data.client_name}</strong> is requesting access to
            your OpenHEXA workspaces on{" "}
            <strong className="text-foreground">{data.openhexa_host}</strong>. After you connect,
            you will return to{" "}
            <code className="rounded bg-muted px-1 py-0.5 text-xs">{data.redirect_host}</code>.
          </p>

          <Card>
            <CardHeader>
              <CardTitle>Workspaces & permissions</CardTitle>
              <CardDescription>
                Enter a slug, workspace token (from{" "}
                <a
                  href={data.openhexa_url}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="text-primary underline-offset-4 hover:underline"
                >
                  OpenHEXA
                </a>{" "}
                → Pipelines → Create → CLI tab) and permission level for each workspace. Direct MCP
                tools are always read-only; this level controls what <code className="text-xs">hexa</code>{" "}
                CLI sessions may modify. You can adjust levels or revoke access anytime on your
                account page.
              </CardDescription>
            </CardHeader>
            <CardContent>
              <form onSubmit={handleConnect} className="space-y-4">
                <div className="space-y-3">
                  {rows.map((row, index) => (
                    <div
                      key={index}
                      className="grid gap-3 rounded-md border border-border p-3 sm:grid-cols-[1fr_1fr_10rem_auto] sm:items-end"
                    >
                      <div className="space-y-1">
                        <Label htmlFor={`slug-${index}`}>Workspace slug</Label>
                        <Input
                          id={`slug-${index}`}
                          placeholder="my-workspace"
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
                        <Label htmlFor={`preset-${index}`}>Preset</Label>
                        <Select
                          value={row.preset}
                          onValueChange={(value) => updateRow(index, { preset: value as PresetId })}
                        >
                          <SelectTrigger id={`preset-${index}`}>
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
                      {rows.length > 1 && (
                        <Button
                          type="button"
                          variant="ghost"
                          size="icon"
                          aria-label="Remove workspace row"
                          onClick={() => removeRow(index)}
                        >
                          <Trash2 className="h-4 w-4 text-muted-foreground" />
                        </Button>
                      )}
                    </div>
                  ))}
                </div>

                <Button type="button" variant="link" size="sm" className="px-0" onClick={addRow}>
                  <Plus className="h-4 w-4" />
                  Add another workspace
                </Button>

                <dl className="grid gap-2 rounded-md bg-muted/70 p-3 text-xs sm:grid-cols-3">
                  {data.presets.map((preset) => (
                    <div key={preset.id}>
                      <dt className="font-semibold text-foreground">{preset.label}</dt>
                      <dd className="mt-0.5 text-muted-foreground">{preset.description}</dd>
                    </div>
                  ))}
                </dl>

                <div className="flex justify-end gap-2 pt-2">
                  <Button
                    type="button"
                    variant="outline"
                    disabled={submitting}
                    onClick={handleCancel}
                  >
                    Cancel
                  </Button>
                  <Button type="submit" disabled={submitting}>
                    {submitting ? "Connecting…" : "Connect"}
                  </Button>
                </div>
              </form>
            </CardContent>
          </Card>

          <p className="text-xs text-muted-foreground">
            OpenHEXA Companion stores your workspace tokens encrypted and never exposes them to the
            AI client.
          </p>
        </>
      )}
    </Layout>
  );
}
