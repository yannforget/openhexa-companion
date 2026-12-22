import { useEffect, useState } from "react";
import { CliSessionsCard } from "@/components/CliSessionsCard";
import { ClientsCard } from "@/components/ClientsCard";
import { APP_NAME, Layout } from "@/components/Layout";
import { SetupCard } from "@/components/SetupCard";
import { WorkspacesCard } from "@/components/WorkspacesCard";
import { FormError } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  type AccountData,
  ApiError,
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
    void loadAccount();
  }, []);

  async function loadAccount() {
    setError(null);
    try {
      setAccount(await fetchAccount());
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not load your account.");
    }
  }

  /** Run an action and show the updated account. Returns whether it succeeded. */
  async function runAction(action: () => Promise<AccountData>): Promise<boolean> {
    setError(null);
    setBusy(true);
    try {
      setAccount(await action());
      return true;
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        // The session ended while the page was open: go back to the sign-in form.
        setAccount(
          (current) =>
            current && { ...current, session: null, workspaces: [], grants: [], cli_sessions: [] },
        );
      }
      setError(err instanceof ApiError ? err.message : "The request failed. Try again.");
      return false;
    } finally {
      setBusy(false);
    }
  }

  return (
    <Layout
      title={APP_NAME}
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

      {error && <FormError>{error}</FormError>}

      {!account ? (
        error ? (
          <Button type="button" variant="outline" onClick={loadAccount}>
            Try again
          </Button>
        ) : (
          <p className="text-sm text-muted-foreground">Loading…</p>
        )
      ) : (
        <>
          <SetupCard
            mcpUrl={account.config.mcp_url}
            skillUrl={account.config.skill_url}
            collapsed={account.grants.length > 0}
          />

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

          {account.session && (
            <>
              <ClientsCard
                grants={account.grants}
                workspaces={account.workspaces}
                presets={account.presets}
                busy={busy}
                onUpdateGrant={(grantId, slug, level) =>
                  runAction(() => updateGrantWorkspaces(grantId, { [slug]: level }))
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
        </>
      )}
    </Layout>
  );
}
