import { useEffect, useState } from "react";
import { CliSessionsCard } from "@/components/CliSessionsCard";
import { ClientsCard } from "@/components/ClientsCard";
import { Layout } from "@/components/Layout";
import { SetupCard } from "@/components/SetupCard";
import { WorkspacesCard } from "@/components/WorkspacesCard";
import { Alert } from "@/components/ui/badge";
import {
  type AccountData,
  ApiError,
  type PresetId,
  addWorkspace,
  disconnectGrant,
  fetchAccount,
  forgetWorkspace,
  logout,
  revokeAllCliSessions,
  revokeCliSession,
  updateGrantWorkspaces,
} from "@/lib/api";

export function AccountPage() {
  const [account, setAccount] = useState<AccountData | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    fetchAccount()
      .then(setAccount)
      .catch((err) => setError(err instanceof ApiError ? err.message : "Could not load your account."));
  }, []);

  async function runAction(action: () => Promise<AccountData>) {
    setError(null);
    setBusy(true);
    try {
      setAccount(await action());
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Request failed.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <Layout
      title="OpenHEXA Companion"
      userEmail={account?.session?.user_email}
      version={account?.config.version}
      onLogout={() => runAction(logout)}
    >
      {account && (
        <p className="text-sm text-muted-foreground">
          Connect AI clients such as Claude or ChatGPT to your OpenHEXA workspaces on{" "}
          <strong className="text-foreground">{account.config.openhexa_host}</strong> and manage their
          access.
        </p>
      )}

      {error && <Alert>{error}</Alert>}

      {!account ? (
        <p className="text-sm text-muted-foreground">Loading…</p>
      ) : (
        <>
          <SetupCard mcpUrl={account.config.mcp_url} skillUrl={account.config.skill_url} />

          {account.session && (
            <>
              <ClientsCard
                grants={account.grants}
                workspaces={account.workspaces}
                presets={account.presets}
                busy={busy}
                onUpdateGrant={(grantId, workspaces: Record<string, PresetId | null>) =>
                  runAction(() => updateGrantWorkspaces(grantId, workspaces))
                }
                onDisconnect={(grantId) => runAction(() => disconnectGrant(grantId))}
              />
              <CliSessionsCard
                sessions={account.cli_sessions}
                busy={busy}
                onRevoke={(sessionId) => runAction(() => revokeCliSession(sessionId))}
                onRevokeAll={() => runAction(revokeAllCliSessions)}
              />
            </>
          )}

          <WorkspacesCard
            signedIn={account.session !== null}
            openhexaUrl={account.config.openhexa_url}
            workspaces={account.workspaces}
            busy={busy}
            onAddWorkspace={async (slug, token) => {
              setError(null);
              setBusy(true);
              try {
                setAccount(await addWorkspace(slug, token));
              } finally {
                setBusy(false);
              }
            }}
            onForgetWorkspace={(slug) => runAction(() => forgetWorkspace(slug))}
          />
        </>
      )}
    </Layout>
  );
}
