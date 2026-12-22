import { Download } from "lucide-react";
import { type ReactNode, useState } from "react";
import { CopyButton } from "@/components/CopyButton";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { List, ListItem } from "@/components/ui/list";
import { DEFAULT_STORAGE_HOST, cn } from "@/lib/utils";

interface SetupCardProps {
  mcpUrl: string;
  skillUrl: string;
  /** Whether the instructions are hidden until asked for. */
  collapsed: boolean;
}

export function SetupCard({ mcpUrl, skillUrl, collapsed }: SetupCardProps) {
  const [toggled, setToggled] = useState(false);
  const open = collapsed === toggled;

  return (
    <Card>
      <CardHeader className="pb-6">
        <div className="flex items-center justify-between gap-4">
          <CardTitle>Connect an AI client</CardTitle>
          {collapsed && (
            <Button
              type="button"
              variant="outline"
              size="sm"
              className="shrink-0"
              aria-expanded={open}
              aria-controls="setup"
              onClick={() => setToggled(!toggled)}
            >
              {open ? "Hide setup" : "Show setup"}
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
      <CardContent id="setup" hidden={!open} className="space-y-6">
        <SetupSection
          title="Add the connector"
          description="Add a remote MCP server, often called a connector, to your AI client with this URL. You will then be asked to sign in and select the workspaces you want to share."
        >
          <List>
            <CopyRow value={mcpUrl} />
          </List>
        </SetupSection>

        <SetupSection
          title="Allow network access"
          description="If your AI client runs code in a cloud sandbox, allow the sandbox to connect to these hosts. On Team and Enterprise plans, this is usually done by an admin."
        >
          <List>
            <CopyRow value={new URL(mcpUrl).hostname}>
              Required to run <code>hexa</code> commands.
            </CopyRow>
            <CopyRow value={DEFAULT_STORAGE_HOST}>
              Required to read dataset files. Some OpenHEXA instances use a different host.
            </CopyRow>
          </List>
        </SetupSection>

        <SetupSection
          title="Install the skill"
          description="We recommend adding the openhexa-companion skill to your AI client. It explains how OpenHEXA workspaces work and how to use them."
        >
          <Button asChild variant="outline" size="sm">
            <a href={skillUrl}>
              <Download className="h-3.5 w-3.5" />
              Download the skill (.zip)
            </a>
          </Button>
        </SetupSection>
      </CardContent>
    </Card>
  );
}

interface SetupSectionProps {
  title: string;
  description: string;
  children: ReactNode;
}

function SetupSection({ title, description, children }: SetupSectionProps) {
  return (
    <section className="space-y-3 text-sm">
      <div className="space-y-1">
        <h3 className="font-semibold">{title}</h3>
        <p className="text-muted-foreground">{description}</p>
      </div>
      {children}
    </section>
  );
}

function CopyRow({ value, children }: { value: string; children?: ReactNode }) {
  return (
    // The copy button has its own padding, which lines its icon up with the row's.
    <ListItem className={cn("flex items-center justify-between gap-3 pr-1", children ? "py-2" : "py-1")}>
      <div className="min-w-0 space-y-1">
        <code className="block text-xs wrap-anywhere">{value}</code>
        {children && <p className="text-xs text-muted-foreground">{children}</p>}
      </div>
      <CopyButton value={value} label={value} variant="ghost" size="sm" compact />
    </ListItem>
  );
}
