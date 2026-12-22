import { useRef, useState } from "react";
import { AccessTokensLink, WorkspaceTokenForm } from "@/components/WorkspaceTokenForm";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { ConfirmDialog } from "@/components/ui/dialog";
import type { StoredWorkspace } from "@/lib/api";

interface WorkspacesCardProps {
  signedIn: boolean;
  openhexaUrl: string;
  workspaces: StoredWorkspace[];
  busy: boolean;
  onAddWorkspace: (slug: string, token: string) => Promise<void>;
  onForgetWorkspace: (slug: string) => Promise<boolean>;
}

export function WorkspacesCard({
  signedIn,
  openhexaUrl,
  workspaces,
  busy,
  onAddWorkspace,
  onForgetWorkspace,
}: WorkspacesCardProps) {
  const [confirmForget, setConfirmForget] = useState<StoredWorkspace | null>(null);
  const titleRef = useRef<HTMLHeadingElement>(null);

  return (
    <div className="space-y-6">
      {signedIn && (
        <Card>
          <CardHeader>
            <CardTitle ref={titleRef}>Workspaces</CardTitle>
            <CardDescription>
              Workspaces you have added to Companion. Removing a workspace deletes its token from this
              server and revokes its active CLI sessions, but the token remains valid in OpenHEXA.
            </CardDescription>
          </CardHeader>
          <CardContent>
            {workspaces.length === 0 ? (
              <p className="text-sm text-muted-foreground">
                You haven't added any workspaces yet.
              </p>
            ) : (
              <ul className="divide-y divide-border rounded-md border border-border">
                {workspaces.map((ws) => (
                  <li
                    key={ws.slug}
                    className="flex items-center justify-between gap-3 px-3 py-3 text-sm"
                  >
                    <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
                      <span className="font-medium">{ws.name}</span>
                      <code className="text-xs wrap-anywhere text-muted-foreground">{ws.slug}</code>
                      {ws.token_rejected && (
                        <Badge variant="destructive">Token rejected</Badge>
                      )}
                    </div>
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      disabled={busy}
                      className="text-destructive border-destructive/30 hover:bg-destructive/5 shrink-0"
                      aria-label={`Remove ${ws.name}`}
                      onClick={() => setConfirmForget(ws)}
                    >
                      Remove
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
            Enter the slug or address of a workspace and its token, which you can find in OpenHEXA
            under <AccessTokensLink openhexaUrl={openhexaUrl} />.
          </CardDescription>
        </CardHeader>
        <CardContent>
          <WorkspaceTokenForm
            // Start afresh after signing in or out, without the previous error.
            key={String(signedIn)}
            submitLabel={signedIn ? "Add workspace" : "Sign in"}
            disabled={busy}
            onSubmit={onAddWorkspace}
          />
        </CardContent>
      </Card>

      <ConfirmDialog
        open={confirmForget !== null}
        title={`Remove ${confirmForget?.name ?? ""}?`}
        description="Connected clients will lose access to this workspace, and its active CLI sessions will be revoked."
        confirmLabel="Remove"
        busy={busy}
        onOpenChange={(open) => {
          if (!open) setConfirmForget(null);
        }}
        onConfirm={async () => {
          if (!confirmForget) return;
          const target = confirmForget.slug;
          setConfirmForget(null);
          if (await onForgetWorkspace(target)) titleRef.current?.focus();
        }}
      />
    </div>
  );
}
