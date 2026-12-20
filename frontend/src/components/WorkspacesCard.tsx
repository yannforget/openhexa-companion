import { type FormEvent, useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { ConfirmDialog } from "@/components/ui/dialog";
import { Input, Label } from "@/components/ui/input";
import type { StoredWorkspace } from "@/lib/api";

interface WorkspacesCardProps {
  signedIn: boolean;
  openhexaUrl: string;
  workspaces: StoredWorkspace[];
  busy: boolean;
  onAddWorkspace: (slug: string, token: string) => Promise<void>;
  onForgetWorkspace: (slug: string) => Promise<void>;
}

export function WorkspacesCard({
  signedIn,
  openhexaUrl,
  workspaces,
  busy,
  onAddWorkspace,
  onForgetWorkspace,
}: WorkspacesCardProps) {
  const [slug, setSlug] = useState("");
  const [token, setToken] = useState("");
  const [confirmForget, setConfirmForget] = useState<StoredWorkspace | null>(null);

  async function handleSubmit(event: FormEvent) {
    event.preventDefault();
    await onAddWorkspace(slug.trim(), token.trim());
    setSlug("");
    setToken("");
  }

  return (
    <div className="space-y-6">
      {signedIn && (
        <Card>
          <CardHeader>
            <CardTitle>Workspaces</CardTitle>
            <CardDescription>
              Workspaces whose token you gave the companion. <em>Forget</em> removes the stored
              token and revokes active CLI sessions, but does not revoke the token in OpenHEXA.
            </CardDescription>
          </CardHeader>
          <CardContent>
            {workspaces.length === 0 ? (
              <p className="text-sm text-muted-foreground">
                You have not added any workspace token yet.
              </p>
            ) : (
              <ul className="divide-y divide-border rounded-md border border-border">
                {workspaces.map((ws) => (
                  <li
                    key={ws.slug}
                    className="flex flex-wrap items-center justify-between gap-3 px-3 py-3 text-sm"
                  >
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-medium">{ws.name}</span>
                      <code className="text-xs text-muted-foreground">{ws.slug}</code>
                      {ws.token_rejected && (
                        <Badge variant="destructive">Token rejected — replace below</Badge>
                      )}
                    </div>
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      disabled={busy}
                      className="text-destructive border-destructive/30 hover:bg-destructive/5"
                      onClick={() => setConfirmForget(ws)}
                    >
                      Forget
                    </Button>
                  </li>
                ))}
              </ul>
            )}
          </CardContent>
        </Card>
      )}

      <Card>
        <CardHeader>
          <CardTitle>{signedIn ? "Add a workspace or replace a token" : "Sign in"}</CardTitle>
          <CardDescription>
            Enter a workspace slug and its token. In{" "}
            <a
              href={openhexaUrl}
              target="_blank"
              rel="noopener noreferrer"
              className="text-primary underline-offset-4 hover:underline"
            >
              OpenHEXA
            </a>
            , open the workspace, go to <strong>Pipelines → Create</strong> and copy the token from
            the CLI tab.
          </CardDescription>
        </CardHeader>
        <CardContent>
          <form onSubmit={handleSubmit} className="space-y-4">
            <div className="grid gap-4 sm:grid-cols-2">
              <div className="space-y-1.5">
                <Label htmlFor="ws-slug">Workspace slug</Label>
                <Input
                  id="ws-slug"
                  placeholder="my-workspace"
                  autoComplete="off"
                  required
                  value={slug}
                  onChange={(e) => setSlug(e.target.value)}
                />
              </div>
              <div className="space-y-1.5">
                <Label htmlFor="ws-token">Workspace token</Label>
                <Input
                  id="ws-token"
                  type="password"
                  placeholder="Paste token"
                  autoComplete="off"
                  required
                  value={token}
                  onChange={(e) => setToken(e.target.value)}
                />
              </div>
            </div>
            <div className="flex justify-end">
              <Button type="submit" disabled={busy}>
                {signedIn ? "Add workspace" : "Sign in"}
              </Button>
            </div>
          </form>
        </CardContent>
      </Card>

      <ConfirmDialog
        open={confirmForget !== null}
        title={`Forget ${confirmForget?.name ?? ""}?`}
        description="Your connected AI clients will lose access to this workspace and its active CLI sessions will be revoked."
        confirmLabel="Forget"
        busy={busy}
        onOpenChange={(open) => {
          if (!open) setConfirmForget(null);
        }}
        onConfirm={async () => {
          if (!confirmForget) return;
          const target = confirmForget.slug;
          setConfirmForget(null);
          await onForgetWorkspace(target);
        }}
      />
    </div>
  );
}
