import { AccountPage } from "@/pages/AccountPage";
import { ApprovePage } from "@/pages/ApprovePage";
import { CliCallbackPage } from "@/pages/CliCallbackPage";
import { ConnectPage } from "@/pages/ConnectPage";

export function App() {
  const path = window.location.pathname.replace(/\/+$/, "");
  if (path === "/connect") {
    return <ConnectPage />;
  }
  if (path === "/cli/callback") {
    return <CliCallbackPage />;
  }
  if (path.startsWith("/approve/")) {
    return <ApprovePage />;
  }
  return <AccountPage />;
}
