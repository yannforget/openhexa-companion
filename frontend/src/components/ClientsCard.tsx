import { useEffect, useRef, useState } from "react";
import { Badge } from "@/components/ui/badge";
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
import { formatDate } from "@/lib/utils";

const NO_ACCESS = "__none__";

interface ClientsCardProps {
  grants: ClientGrant[];
  workspaces: StoredWorkspace[];
  presets: PresetInfo[];
  busy: boolean;
  onUpdateGrant: (grantId: string, slug: string, level: PresetId | null) => Promise<boolean>;
  onDisconnect: (grantId: string) => Promise<boolean>;
}

interface LevelChange {
  grant: ClientGrant;
  workspace: StoredWorkspace;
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
  const [confirmWrite, setConfirmWrite] = useState<LevelChange | null>(null);
  const [savedSelect, setSavedSelect] = useState<string | null>(null);
  /** Selects changed on this page. Their row stays visible after choosing "No access". */
  const [changedSelects, setChangedSelects] = useState<string[]>([]);
  /** Select to focus once its row appears. */
  const pendingFocus = useRef<string | null>(null);
  const titleRef = useRef<HTMLHeadingElement>(null);

  useEffect(() => {
    const select = pendingFocus.current && document.getElementById(pendingFocus.current);
    if (select) {
      select.focus();
      pendingFocus.current = null;
    }
  });

  /** Whether the same client was connected again later. */
  function isOlder(grant: ClientGrant): boolean {
    // Grants are sorted from newest to oldest.
    return grants
      .slice(0, grants.findIndex((other) => other.id === grant.id))
      .some((other) => isSameClient(other, grant));
  }

  function clientLabel(grant: ClientGrant): string {
    return isOlder(grant) ? `${grant.name} (connected ${formatDate(grant.created_at)})` : grant.name;
  }

  async function saveLevel({ grant, workspace }: LevelChange, level: PresetId | null) {
    setSavedSelect(null);
    if (await onUpdateGrant(grant.id, workspace.slug, level)) {
      const id = selectId(grant, workspace);
      setSavedSelect(id);
      setChangedSelects((prev) => [...prev, id]);
    } else {
      pendingFocus.current = null;
    }
  }

  function giveAccess(grant: ClientGrant, slug: string) {
    const workspace = workspaces.find((ws) => ws.slug === slug);
    if (busy || !workspace) return;
    pendingFocus.current = selectId(grant, workspace);
    void saveLevel({ grant, workspace }, "read_only");
  }

  function handleLevelChange(change: LevelChange, value: string) {
    // The selects stay enabled while saving, as disabling one would lose its focus.
    if (busy) return;
    if (value === "write") {
      // Let the menu close first, so that the dialog can return focus to the select.
      window.setTimeout(() => setConfirmWrite(change));
    } else {
      void saveLevel(change, value === NO_ACCESS ? null : (value as PresetId));
    }
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle ref={titleRef}>Connected clients</CardTitle>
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
            Add a workspace above to give your connected clients access to it.
          </p>
        ) : (
          <div className="space-y-4">
            <PresetLegend presets={presets} />
            {grants.map((grant) => {
              const older = isOlder(grant);
              const label = clientLabel(grant);
              const isListed = (ws: StoredWorkspace) =>
                Boolean(grant.workspaces[ws.slug]) || changedSelects.includes(selectId(grant, ws));
              const listed = workspaces.filter(isListed);
              const others = workspaces.filter((ws) => !isListed(ws));
              return (
                <div key={grant.id} className="rounded-md border border-border p-4 space-y-3">
                  <div className="flex items-start justify-between gap-4">
                    <div>
                      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                        <h3 className="font-medium">{grant.name}</h3>
                        {older && <Badge variant="secondary">Older</Badge>}
                      </div>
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
                      aria-label={`Disconnect ${label}`}
                      onClick={() => setConfirmGrant(grant)}
                    >
                      Disconnect
                    </Button>
                  </div>
                  {older && (
                    <p className="text-xs text-muted-foreground">
                      This client was connected again later. You can disconnect this entry if you no longer
                      use it.
                    </p>
                  )}

                  {listed.length === 0 ? (
                    <p className="text-sm text-muted-foreground">
                      This client doesn't have access to any workspace.
                    </p>
                  ) : (
                    <div className="divide-y divide-border rounded-md border border-border">
                      {listed.map((ws) => {
                        const current = grant.workspaces[ws.slug] ?? NO_ACCESS;
                        return (
                          <div
                            key={ws.slug}
                            className="flex flex-col gap-2 px-3 py-2.5 sm:flex-row sm:items-center sm:gap-3"
                          >
                            <div className="min-w-0 flex-1">
                              <span className="text-sm font-medium">{ws.name}</span>{" "}
                              <code className="block text-xs wrap-anywhere text-muted-foreground sm:inline">{ws.slug}</code>
                            </div>
                            <div className="flex shrink-0 items-center gap-2 sm:flex-row-reverse">
                              <div className="w-44">
                                <Select
                                  value={current}
                                  onValueChange={(value) =>
                                    handleLevelChange({ grant, workspace: ws }, value)
                                  }
                                >
                                  <SelectTrigger
                                    id={selectId(grant, ws)}
                                    aria-label={`Permission of ${label} for ${ws.name}`}
                                  >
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
                              <span role="status" className="text-xs text-muted-foreground">
                                {savedSelect === selectId(grant, ws) && "Saved"}
                              </span>
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  )}

                  {others.length > 0 && (
                    <Select value="" onValueChange={(slug) => giveAccess(grant, slug)}>
                      <SelectTrigger
                        className="w-auto max-w-full"
                        aria-label={`Share a workspace with ${label}`}
                      >
                        <SelectValue placeholder="Share a workspace" />
                      </SelectTrigger>
                      <SelectContent>
                        {others.map((ws) => (
                          <SelectItem key={ws.slug} value={ws.slug}>
                            {ws.name}
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </CardContent>

      <ConfirmDialog
        open={confirmGrant !== null}
        title={`Disconnect ${confirmGrant ? clientLabel(confirmGrant) : ""}?`}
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
          if (await onDisconnect(id)) titleRef.current?.focus();
        }}
      />

      <ConfirmDialog
        open={confirmWrite !== null}
        title={
          confirmWrite
            ? `Give ${clientLabel(confirmWrite.grant)} write access to ${confirmWrite.workspace.name}?`
            : ""
        }
        description={presets.find((preset) => preset.id === "write")?.description ?? ""}
        confirmLabel="Give write access"
        destructive={false}
        onOpenChange={(open) => {
          if (!open) setConfirmWrite(null);
        }}
        onConfirm={() => {
          if (!confirmWrite) return;
          setConfirmWrite(null);
          void saveLevel(confirmWrite, "write");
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

/** Whether two grants look like the same client connected twice. */
function isSameClient(a: ClientGrant, b: ClientGrant): boolean {
  // The `hexa` CLI uses another local port each time it signs in.
  const withoutPorts = (hosts: string) => hosts.replace(/:\d+/g, "");
  return a.name === b.name && withoutPorts(a.hosts) === withoutPorts(b.hosts);
}

function selectId(grant: ClientGrant, workspace: StoredWorkspace): string {
  return `permission-${grant.id}-${workspace.slug}`;
}
