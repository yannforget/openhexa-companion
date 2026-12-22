import { useState } from "react";
import { CopyButton } from "@/components/CopyButton";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { DEFAULT_STORAGE_HOST } from "@/lib/utils";

interface SetupCardProps {
  mcpUrl: string;
  skillUrl: string;
  /** Whether the steps are hidden until asked for. */
  collapsed: boolean;
}

export function SetupCard({ mcpUrl, skillUrl, collapsed }: SetupCardProps) {
  const [toggled, setToggled] = useState(false);
  const open = collapsed === toggled;

  return (
    <Card>
      <CardHeader className={open ? undefined : "pb-6"}>
        <div className="flex items-center justify-between gap-4">
          <CardTitle>Connect an AI client</CardTitle>
          {collapsed && (
            <Button
              type="button"
              variant="outline"
              size="sm"
              className="shrink-0"
              aria-expanded={open}
              aria-controls="setup-steps"
              onClick={() => setToggled(!toggled)}
            >
              {open ? "Hide steps" : "Show steps"}
            </Button>
          )}
        </div>
        {open && (
          <CardDescription>
            Your OpenHEXA workspace tokens are stored encrypted on this server and are never shared with
            the clients you connect.
          </CardDescription>
        )}
      </CardHeader>
      <CardContent id="setup-steps" hidden={!open} className="space-y-4 text-sm">
        <ol className="list-decimal space-y-3 pl-5">
          <li>
            Add a remote MCP server, often called a connector, to your AI client with this URL:
            <CopyValue value={mcpUrl} />
            <p className="mt-1 text-xs text-muted-foreground">
              You will be asked to sign in, so no API key is needed.
            </p>
          </li>
          <li>
            Sign in from your AI client, then select the workspaces you want to give it access to.
          </li>
          <li>
            If your AI client runs code in a cloud sandbox, allow the sandbox to connect to the
            following hosts. On Team and Enterprise plans, this is usually done by an admin.
            <CopyValue value={new URL(mcpUrl).hostname} />
            <p className="mt-1 text-xs text-muted-foreground">
              Required to run <code>hexa</code> commands.
            </p>
            <CopyValue value={DEFAULT_STORAGE_HOST} />
            <p className="mt-1 text-xs text-muted-foreground">
              Required to read dataset files. Some OpenHEXA instances store their files on a different
              host.
            </p>
          </li>
        </ol>
        <p className="text-xs text-muted-foreground">
          We also recommend installing the{" "}
          <a
            href={skillUrl}
            target="_blank"
            rel="noopener noreferrer"
            className="text-primary underline underline-offset-4"
          >
            openhexa-companion skill
          </a>
          , which helps AI clients work with OpenHEXA.
        </p>
      </CardContent>
    </Card>
  );
}

function CopyValue({ value }: { value: string }) {
  return (
    <div className="mt-2 flex items-center gap-2 rounded-md border border-border bg-muted px-3 py-2">
      <code className="min-w-0 flex-1 break-all font-mono text-xs">{value}</code>
      <CopyButton value={value} label={value} variant="outline" size="sm" />
    </div>
  );
}
