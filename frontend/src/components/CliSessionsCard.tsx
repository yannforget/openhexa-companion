import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import type { ActiveCliSession, PresetId } from "@/lib/api";

const LEVEL_LABELS: Record<PresetId, string> = {
  read_only: "Read-only",
  builder: "Builder",
  full: "Full",
};

interface CliSessionsCardProps {
  sessions: ActiveCliSession[];
  busy: boolean;
  onRevoke: (sessionId: string) => Promise<void>;
  onRevokeAll: () => Promise<void>;
}

export function CliSessionsCard({
  sessions,
  busy,
  onRevoke,
  onRevokeAll,
}: CliSessionsCardProps) {
  return (
    <Card>
      <CardHeader>
        <div className="flex items-start justify-between gap-4">
          <div className="space-y-1.5">
            <CardTitle>Active CLI sessions</CardTitle>
            <CardDescription>
              Short-lived tokens minted by AI agents for running <code className="text-xs">hexa</code>{" "}
              against the guardrailed proxy.
            </CardDescription>
          </div>
          {sessions.length > 1 && (
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={busy}
              className="text-destructive border-destructive/30 hover:bg-destructive/5 shrink-0"
              onClick={onRevokeAll}
            >
              Revoke all
            </Button>
          )}
        </div>
      </CardHeader>
      <CardContent>
        {sessions.length === 0 ? (
          <p className="text-sm text-muted-foreground">No active CLI sessions.</p>
        ) : (
          <ul className="divide-y divide-border rounded-md border border-border">
            {sessions.map((item) => (
              <li
                key={item.id}
                className="flex flex-wrap items-center justify-between gap-3 px-3 py-3 text-sm"
              >
                <div className="space-y-1">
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
                  onClick={() => onRevoke(item.id)}
                >
                  Revoke
                </Button>
              </li>
            ))}
          </ul>
        )}
      </CardContent>
    </Card>
  );
}

function formatExpiry(iso: string): string {
  const remainingSec = Math.max(0, Math.round((Date.parse(iso) - Date.now()) / 1000));
  if (remainingSec < 60) return `in ${remainingSec}s`;
  const mins = Math.round(remainingSec / 60);
  return `in ${mins}m`;
}
