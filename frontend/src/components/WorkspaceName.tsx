import { Badge } from "@/components/ui/badge";

interface WorkspaceNameProps {
  name: string;
  slug: string;
  tokenRejected?: boolean;
}

/** Workspace name with its slug underneath, used in every list of workspaces. */
export function WorkspaceName({ name, slug, tokenRejected = false }: WorkspaceNameProps) {
  return (
    <div className="min-w-0 space-y-1">
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <span className="font-medium">{name}</span>
        {tokenRejected && <Badge variant="destructive">Token rejected</Badge>}
      </div>
      <code className="block text-xs wrap-anywhere text-muted-foreground">{slug}</code>
    </div>
  );
}
