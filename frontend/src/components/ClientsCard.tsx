import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { ConfirmDialog } from "@/components/ui/dialog";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import type { ClientGrant, PresetId, PresetInfo, StoredWorkspace } from "@/lib/api";

const NO_ACCESS = "__none__";

interface ClientsCardProps {
  grants: ClientGrant[];
  workspaces: StoredWorkspace[];
  presets: PresetInfo[];
  busy: boolean;
  onUpdateGrant: (grantId: string, workspaces: Record<string, PresetId | null>) => Promise<void>;
  onDisconnect: (grantId: string) => Promise<void>;
}

export function ClientsCard({
  grants,
  workspaces,
  presets,
  busy,
  onUpdateGrant,
  onDisconnect,
}: ClientsCardProps) {
  const [confirmGrant, setConfirmGrant] = useState<ClientGrant | null>(null);

  async function handlePresetChange(grant: ClientGrant, slug: string, value: string) {
    const next: Record<string, PresetId | null> = {};
    for (const ws of workspaces) {
      next[ws.slug] = grant.workspaces[ws.slug] ?? null;
    }
    next[slug] = value === NO_ACCESS ? null : (value as PresetId);
    await onUpdateGrant(grant.id, next);
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>Connected clients</CardTitle>
        <CardDescription>
          Choose what each client can access. The permission level applies to{" "}
          <code className="text-xs">hexa</code> commands, as MCP tools are always read-only, and changes
          take effect immediately.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        {grants.length === 0 ? (
          <p className="text-sm text-muted-foreground">
            No clients are connected yet. Once you connect one, you can manage its access here.
          </p>
        ) : workspaces.length === 0 ? (
          <p className="text-sm text-muted-foreground">
            Add a workspace below to give your connected clients access to it.
          </p>
        ) : (
          <div className="space-y-4">
            <PresetLegend presets={presets} />
            {grants.map((grant) => (
              <div key={grant.id} className="rounded-md border border-border p-4 space-y-3">
                <div className="flex items-start justify-between gap-4">
                  <div>
                    <h3 className="font-medium">{grant.name}</h3>
                    <p className="text-xs text-muted-foreground">
                      {grant.hosts ? `${grant.hosts} · ` : ""}connected{" "}
                      {formatDate(grant.created_at)}, last used {formatDate(grant.last_used_at)}
                    </p>
                  </div>
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    disabled={busy}
                    className="text-destructive border-destructive/30 hover:bg-destructive/5"
                    onClick={() => setConfirmGrant(grant)}
                  >
                    Disconnect
                  </Button>
                </div>

                <div className="divide-y divide-border rounded-md border border-border">
                  {workspaces.map((ws) => {
                    const current = grant.workspaces[ws.slug] ?? NO_ACCESS;
                    return (
                      <div
                        key={ws.slug}
                        className="flex flex-wrap items-center justify-between gap-3 px-3 py-2.5"
                      >
                        <div className="min-w-0">
                          <span className="text-sm font-medium">{ws.name}</span>{" "}
                          <code className="text-xs text-muted-foreground">{ws.slug}</code>
                        </div>
                        <div className="w-44">
                          <Select
                            value={current}
                            disabled={busy}
                            onValueChange={(value) => handlePresetChange(grant, ws.slug, value)}
                          >
                            <SelectTrigger aria-label={`Permission for ${ws.slug}`}>
                              <SelectValue />
                            </SelectTrigger>
                            <SelectContent>
                              <SelectItem value={NO_ACCESS}>No access</SelectItem>
                              {presets.map((preset) => (
                                <SelectItem key={preset.id} value={preset.id}>
                                  {preset.label}
                                </SelectItem>
                              ))}
                            </SelectContent>
                          </Select>
                        </div>
                      </div>
                    );
                  })}
                </div>
              </div>
            ))}
          </div>
        )}
      </CardContent>

      <ConfirmDialog
        open={confirmGrant !== null}
        title={`Disconnect ${confirmGrant?.name ?? ""}?`}
        description="This client will immediately lose access to your workspaces, and its active CLI sessions will be revoked."
        confirmLabel="Disconnect"
        busy={busy}
        onOpenChange={(open) => {
          if (!open) setConfirmGrant(null);
        }}
        onConfirm={async () => {
          if (!confirmGrant) return;
          const id = confirmGrant.id;
          setConfirmGrant(null);
          await onDisconnect(id);
        }}
      />
    </Card>
  );
}

function PresetLegend({ presets }: { presets: PresetInfo[] }) {
  return (
    <dl className="grid gap-2 rounded-md bg-muted/70 p-3 text-xs sm:grid-cols-2">
      {presets.map((preset) => (
        <div key={preset.id}>
          <dt className="font-semibold text-foreground">{preset.label}</dt>
          <dd className="mt-0.5 text-muted-foreground">{preset.description}</dd>
        </div>
      ))}
    </dl>
  );
}

function formatDate(iso: string): string {
  return iso.slice(0, 10);
}
