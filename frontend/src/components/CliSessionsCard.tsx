import { useRef, useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { ConfirmDialog } from "@/components/ui/dialog";
import type { ActiveCliSession, PresetId } from "@/lib/api";
import { formatExpiry } from "@/lib/utils";

const LEVEL_LABELS: Record<PresetId, string> = {
  read_only: "Read-only",
  write: "Write",
};

interface CliSessionsCardProps {
  sessions: ActiveCliSession[];
  busy: boolean;
  onRevoke: (sessionId: string) => Promise<boolean>;
  onRevokeAll: () => Promise<boolean>;
}

export function CliSessionsCard({
  sessions,
  busy,
  onRevoke,
  onRevokeAll,
}: CliSessionsCardProps) {
  const [confirmAll, setConfirmAll] = useState(false);
  const titleRef = useRef<HTMLHeadingElement>(null);

  return (
    <Card>
      <CardHeader>
        <div className="flex items-start justify-between gap-4">
          <div className="space-y-1.5">
            <CardTitle ref={titleRef}>Active CLI sessions</CardTitle>
            <CardDescription>
              Temporary sessions used by clients to run <code className="text-xs">hexa</code> commands,
              valid for 2 hours.
            </CardDescription>
          </div>
          {sessions.length > 1 && (
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={busy}
              className="text-destructive border-destructive/30 hover:bg-destructive/5 shrink-0"
              onClick={() => setConfirmAll(true)}
            >
              Revoke all
            </Button>
          )}
        </div>
      </CardHeader>
      <CardContent>
        {sessions.length === 0 ? (
          <p className="text-sm text-muted-foreground">There are no active CLI sessions.</p>
        ) : (
          <ul className="divide-y divide-border rounded-md border border-border">
            {sessions.map((item) => (
              <li
                key={item.id}
                className="flex items-center justify-between gap-3 px-3 py-3 text-sm"
              >
                <div className="min-w-0 space-y-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-medium">{item.workspace}</span>
                    <span className="text-xs text-muted-foreground">via {item.client_name}</span>
                  </div>
                  <div className="flex flex-wrap items-center gap-1.5">
                    <Badge variant={item.level === "read_only" ? "secondary" : "default"}>
                      {LEVEL_LABELS[item.level] ?? item.level}
                    </Badge>
                    <span className="text-xs text-muted-foreground">
                      · expires {formatExpiry(item.expires_at)}
                    </span>
                  </div>
                </div>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  disabled={busy}
                  aria-label={`Revoke the session of ${item.client_name} on ${item.workspace}`}
                  onClick={async () => {
                    if (await onRevoke(item.id)) titleRef.current?.focus();
                  }}
                >
                  Revoke
                </Button>
              </li>
            ))}
          </ul>
        )}
      </CardContent>

      <ConfirmDialog
        open={confirmAll}
        title="Revoke all CLI sessions?"
        description="All running hexa sessions will stop working immediately. Your clients stay connected and can start new ones."
        confirmLabel="Revoke all"
        busy={busy}
        onOpenChange={setConfirmAll}
        onConfirm={async () => {
          setConfirmAll(false);
          if (await onRevokeAll()) titleRef.current?.focus();
        }}
      />
    </Card>
  );
}
