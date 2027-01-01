import { useEffect, useRef, useState } from "react";
import LandingPage, { clearLandingFilters, savedHistoryListParams } from "./LandingPage";
import { nextChart, type ChartSource } from "./chartSequence";
import FolderViewer from "./FolderViewer";
import AccuracyView from "./AccuracyView";
import ManualReviewView from "./ManualReviewView";
import PlaygroundView from "./PlaygroundView";
import UsersView from "./UsersView";
import SearchView from "./SearchView";
import LlmCostView from "./LlmCostView";
import ReviewLogView from "./ReviewLogView";
import AllocationView from "./AllocationView";
import LoginPage from "./LoginPage";
import UserProfileMenu from "./UserProfileMenu";
import { readShowArchived, writeShowArchived } from "./tagArchive";
import { readDeploymentChoice, writeDeploymentChoice, type DeploymentChoice } from "./deployment";
import { fetchDbBackendInfo, getAppConfig, fetchDeployments, nextAllocatedRecord, sessionStillValid, type AppConfig, type OutputMode } from "./api";
import { readDbChoice, readsFrom, storeLabel, writeDbChoice, type DbBackendInfo, type DbStore } from "./dbBackend";
import { ClientViewContext, currentAccuracyBasis, isClientCopy, setScoreFinalOnly, setScoringAdmin } from "./clientView";
import { clearSession, initialsOf, readSession, writeSession, type Session } from "./session";


type Route =
  | { view: "landing" }
  | { view: "folder"; folderId: string; mode: OutputMode; from?: ChartSource; page?: number; client?: boolean; start?: boolean }
  | { view: "allocation" }
  | { view: "accuracy" }
  | { view: "manual-review" }
  | { view: "playground" }
  | { view: "users" }
  | { view: "search" }
  | { view: "review-log" }
  | { view: "llm-cost" };

function parseMode(raw: string | null): OutputMode {
  return raw === "imaging" ? "imaging" : "ocr";
}

function parseFrom(raw: string | null): ChartSource | undefined {
  return raw === "accuracy" || raw === "manual-review" ? raw : undefined;
}

function parsePath(pathname: string, search: string): Route {
  const params = new URLSearchParams(search);
  if (pathname === "/accuracy" || pathname === "/accuracy/") {
    return { view: "accuracy" };
  }
  if (pathname === "/manual-review" || pathname === "/manual-review/") {
    return { view: "manual-review" };
  }
  if (pathname === "/playground" || pathname === "/playground/") {
    return { view: "playground" };
  }
  if (pathname === "/users" || pathname === "/users/") {
    return { view: "users" };
  }
  if (pathname === "/search" || pathname === "/search/") {
    return { view: "search" };
  }
  if (pathname === "/llm-cost" || pathname === "/llm-cost/") {
    return { view: "llm-cost" };
  }
  if (pathname === "/review-log" || pathname === "/review-log/") {
    return { view: "review-log" };
  }
  if (pathname === "/allocation" || pathname === "/allocation/") {
    return { view: "allocation" };
  }
  const match = pathname.match(/^\/folders\/([^/]+)\/?$/);
  if (match) {
    return {
      view: "folder",
      folderId: decodeURIComponent(match[1]),
      mode: parseMode(params.get("mode")),
      from: parseFrom(params.get("from")),
      page: Number(params.get("page")) > 0 ? Number(params.get("page")) : undefined,
      client: params.get("view") === "client" || undefined,
      // 2027-01-01 (user: Start): opened from the reviewer's queue -- the expanded view, then the next record.
      start: params.get("start") === "1" || undefined,
    };
  }
  return { view: "landing" };
}

function pathFor(route: Route): string {
  if (route.view === "folder") {
    const base = `/folders/${encodeURIComponent(route.folderId)}`;
    const params = new URLSearchParams();
    if (route.mode === "imaging") params.set("mode", "imaging");
    if (route.from) params.set("from", route.from);
    if (route.page) params.set("page", String(route.page));
    if (route.start) params.set("start", "1");
    // 2026-12-16 (user): a chart opened from the Accuracy page's Client view shows Client in place of Final (LLM).
    // 2026-12-20 (user: "in the URL have mode like view=Client"; "just client and llm_final"): every chart URL names
    // its view -- client, or llm_final (Extracted, Final and Final (LLM)).
    // 2026-12-22 (user: "make it show view=client"): the client's copy is always view=client.
    // 2026-12-23 (user: "In client ui - only client view should be shown and no url ... like view="): the client's
    // copy shows Client only and names no view.
    if (!isClientCopy()) params.set("view", route.client ? "client" : "llm_final");
    const qs = params.toString();
    return qs ? `${base}?${qs}` : base;
  }
  if (route.view === "accuracy") return "/accuracy";
  if (route.view === "manual-review") return "/manual-review";
  if (route.view === "playground") return "/playground";
  if (route.view === "users") return "/users";
  if (route.view === "search") return "/search";
  if (route.view === "review-log") return "/review-log";
  if (route.view === "allocation") return "/allocation";
  if (route.view === "llm-cost") return "/llm-cost";
  return "/";
}


export default function App() {
  const [session, setSession] = useState<Session | null>(readSession);
  const authed = session !== null;
  const isAdmin = session?.user.role === "admin";
  // 2027-01-01 (user): Allocation is for Admins and Leads.
  const canAllocate = isAdmin || session?.user.role === "lead";
  const [route, setRoute] = useState<Route>(() =>
    parsePath(window.location.pathname, window.location.search),
  );
  const [appConfig, setAppConfig] = useState<AppConfig | null>(null);
  // Charts are scored only once /api/config says whether this is the client's copy.
  const [configReady, setConfigReady] = useState(false);
  // Bumped when an admin switches "Include Extracted" (profile menu): the views re-score.
  const [scoring, setScoring] = useState(0);
  setScoringAdmin(isAdmin);
  // Admin store switch (2026-11-14): the deployment's stores, and this browser's choice.
  const [dbInfo, setDbInfo] = useState<DbBackendInfo | null>(null);
  const [dbChoice, setDbChoice] = useState<DbStore | null>(readDbChoice);
  useEffect(() => {
    if (!isAdmin) {
      // Only an admin's choice counts: drop one left from an admin session.
      if (readDbChoice()) writeDbChoice(null);
      setDbChoice(null);
      setDbInfo(null);
      return;
    }
    writeDbChoice(readDbChoice()); // re-sets the cookie for page images after a reload
    fetchDbBackendInfo().then(setDbInfo).catch(() => setDbInfo(null));
  }, [isAdmin]);
  // 2026-12-16 (user): an admin's Show archived; anyone else never shows archived charts.
  const [showArchived, setShowArchived] = useState<boolean>(readShowArchived);
  useEffect(() => {
    if (!isAdmin && readShowArchived()) {
      writeShowArchived(false);
      setShowArchived(false);
    }
  }, [isAdmin]);
  // 2026-12-27 (user): Cosmos deployment versions, for every user; latest by default.
  const [deploymentChoice, setDeploymentChoice] = useState<DeploymentChoice>(readDeploymentChoice);
  const [deployments, setDeployments] = useState<string[]>([]);
  useEffect(() => {
    if (!session) return;
    fetchDeployments()
      .then((info) => setDeployments(info.enabled ? info.versions : []))
      .catch(() => setDeployments([]));
  }, [session]);
  const dbStore: DbStore = dbChoice ?? readsFrom(dbInfo?.configured);
  const onOtherStore = Boolean(dbInfo && dbChoice && dbChoice !== readsFrom(dbInfo.configured));
  const leaveGuard = useRef<((run: () => void) => void) | null>(null);

  function guardedNavigate(next: Route) {
    const go = () => navigate(next);
    if (leaveGuard.current) leaveGuard.current(go);
    else go();
  }

  useEffect(() => {
    const onPop = () =>
      setRoute((previous) => {
        const next = parsePath(window.location.pathname, window.location.search);
        if (previous.view === "accuracy" && next.view === "landing") clearLandingFilters();
        return next;
      });
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
  }, []);

  useEffect(() => {
    let cancelled = false;
    getAppConfig()
      .then((cfg) => {
        if (cancelled) return;
        setScoreFinalOnly(Boolean(cfg.client_view));
        if (cfg.client_view) {
          const here = parsePath(window.location.pathname, window.location.search);
          if (here.view === "folder" && !here.client) window.history.replaceState(null, "", pathFor({ ...here, client: true }));
        }
        setAppConfig(cfg);
        setConfigReady(true);
      })
      .catch(() => {
        if (cancelled) return;
        setAppConfig(null);
        setConfigReady(true);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  function navigate(next: Route) {
    // Accuracy View -> History: History starts unfiltered, not with filters it saved earlier.
    if (route.view === "accuracy" && next.view === "landing") clearLandingFilters();
    const path = pathFor(next);
    const current = `${window.location.pathname}${window.location.search}`;
    if (path !== current) {
      window.history.pushState(null, "", path);
    }
    setRoute(next);
  }

  function handleLoginSuccess(next: Session) {
    writeSession(next);
    setSession(next);
  }

  // 2026-12-30 (user: KV results only after signing out and in): a sign-in the backend no longer accepts (expired,
  // or the backend restarted without AUTH_SECRET) quietly hid admin-only data; check it on load, when the tab comes
  // back and every 5 minutes, and show the sign-in page instead.
  useEffect(() => {
    if (!authed) return;
    let stopped = false;
    const check = () => {
      sessionStillValid().then((ok) => {
        if (!ok && !stopped) handleLogout();
      });
    };
    check();
    const onVisible = () => {
      if (document.visibilityState === "visible") check();
    };
    document.addEventListener("visibilitychange", onVisible);
    const timer = window.setInterval(check, 5 * 60 * 1000);
    return () => {
      stopped = true;
      document.removeEventListener("visibilitychange", onVisible);
      window.clearInterval(timer);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- handleLogout is stable enough: it only clears state
  }, [authed]);

  function handleLogout() {
    writeDbChoice(null);
    setDbChoice(null);
    clearSession();
    setSession(null);
    guardedNavigate({ view: "landing" });
  }

  if (!authed) {
    return (
      <div className="shell shell-login">
        <LoginPage onSuccess={handleLoginSuccess} />
      </div>
    );
  }

  return (
    <div className="shell">
      <header className="topbar">
        <div className="brand">
          <button
            type="button"
            className="brand-home"
            onClick={() => guardedNavigate({ view: "landing" })}
            aria-label="Go to home"
          >
            <img
              className="brand-wordmark"
              src="/advantmed-wordmark.svg"
              alt="Advantmed"
            />
          </button>
          <div>
            <strong>Document Processing AI</strong>
            <p>End to End Imaging Pipeline Results</p>
          </div>
        </div>
        <div className="topbar-meta">
          {onOtherStore ? (
            <span
              className="db-store-badge"
              title={`Admin test mode: this browser reads and writes ${storeLabel(dbChoice)}; the deployment uses ${storeLabel(dbInfo?.configured)}.`}
            >
              {storeLabel(dbChoice)}
            </span>
          ) : null}
          <UserProfileMenu
            displayName={session?.user.name || session?.user.username || "Signed in"}
            initials={session ? initialsOf(session.user) : "U"}
            role={session?.user.role}
            currentView={route.view}
            onOpenPlayground={isAdmin ? () => guardedNavigate({ view: "playground" }) : undefined}
            onOpenUsers={isAdmin ? () => guardedNavigate({ view: "users" }) : undefined}
            onOpenSearch={isAdmin ? () => guardedNavigate({ view: "search" }) : undefined}
            onOpenLlmCost={isAdmin ? () => guardedNavigate({ view: "llm-cost" }) : undefined}
            onOpenReviewLog={() => guardedNavigate({ view: "review-log" })}
            showArchived={showArchived}
            onChangeShowArchived={
              isAdmin
                ? (show) => {
                    writeShowArchived(show);
                    setShowArchived(show);
                    setScoring((n) => n + 1); // the lists reload with or without the archived charts
                  }
                : undefined
            }
            deployments={deployments}
            deploymentChoice={deploymentChoice}
            onChangeDeployment={(choice) => {
              writeDeploymentChoice(choice);
              setDeploymentChoice(choice);
              setScoring((n) => n + 1); // the views reload with that deployment's output
            }}
            dbStore={dbStore}
            dbStores={isAdmin ? dbInfo?.available ?? [] : []}
            onChangeDbStore={
              isAdmin
                ? (store) => {
                    // The deployment's own store needs no override.
                    const next = store === readsFrom(dbInfo?.configured) ? null : store;
                    writeDbChoice(next);
                    setDbChoice(next);
                    setScoring((n) => n + 1); // the views reload from the chosen store
                  }
                : undefined
            }
            // 2026-12-09 (user: "Please remove the switch.. show both"): no No LLM | LLM switch;
            // admins see Extracted and Extracted (LLM) side by side in Page Details.
            onLogout={handleLogout}
          />
        </div>
      </header>
      <main className="main" key={`scoring-${scoring}`}>
        {!configReady ? (
          <div className="workspace">
            <p className="accuracy-note">Loading…</p>
          </div>
        ) : route.view === "landing" ? (
          <LandingPage
            // window.open (not a target=_blank link) so the new tab keeps this tab's sign-in.
            onView={(folderId, mode = "ocr") =>
              window.open(pathFor({ view: "folder", folderId, mode }), "_blank")
            }
            onOpenAccuracy={isAdmin ? () => navigate({ view: "accuracy" }) : undefined}
            onOpenManualReview={() => navigate({ view: "manual-review" })}
            onOpenAllocation={canAllocate ? () => navigate({ view: "allocation" }) : undefined}
            onStart={
              session?.user.role !== "viewer"
                ? (folderId) => navigate({ view: "folder", folderId, mode: "imaging", start: true })
                : undefined
            }
          />
        ) : route.view === "allocation" ? (
          canAllocate ? (
            <AllocationView onBack={() => navigate({ view: "landing" })} />
          ) : (
            <div className="workspace">
              <p className="accuracy-note">This page is for Admins and Leads only.</p>
            </div>
          )
        ) : route.view === "manual-review" ? (
          <ManualReviewView
            onBack={() => navigate({ view: "landing" })}
            onOpenChart={(folderId, page) =>
              navigate({ view: "folder", folderId, mode: "imaging", from: "manual-review", page })
            }
            chartHref={(folderId, page) =>
              pathFor({ view: "folder", folderId, mode: "imaging", from: "manual-review", page })
            }
          />
        ) : route.view === "accuracy" && !isAdmin ? (
          // 2026-11-29 (user): Accuracy View is for admins only.
          <div className="workspace">
            <p className="accuracy-note">This page is for admins only.</p>
          </div>
        ) : route.view === "accuracy" ? (
          <AccuracyView
            onBack={() => navigate({ view: "landing" })}
            onOpenChart={(folderId) =>
              navigate({ view: "folder", folderId, mode: "imaging", from: "accuracy",
                         client: currentAccuracyBasis() === "client" || undefined })
            }
            chartHref={(folderId) =>
              pathFor({ view: "folder", folderId, mode: "imaging", from: "accuracy",
                        client: currentAccuracyBasis() === "client" || undefined })
            }
          />
        ) : route.view === "playground" || route.view === "users" || route.view === "search" ? (
          isAdmin ? (
            route.view === "search" ? (
              <SearchView
                onBack={() => navigate({ view: "landing" })}
                chartHref={(folderId, page) => pathFor({ view: "folder", folderId, mode: "imaging", page })}
              />
            ) : route.view === "users" ? (
              <UsersView onBack={() => navigate({ view: "landing" })} />
            ) : (
              <PlaygroundView config={appConfig} onBack={() => navigate({ view: "landing" })} />
            )
          ) : (
            <div className="workspace">
              <p className="accuracy-note">This page is for admins only.</p>
            </div>
          )
        ) : route.view === "llm-cost" ? (
          isAdmin ? (
            <LlmCostView
              onBack={() => navigate({ view: "landing" })}
              chartHref={(folderId) => pathFor({ view: "folder", folderId, mode: "imaging" })}
            />
          ) : (
            <div className="workspace">
              <p className="accuracy-note">This page is for admins only.</p>
            </div>
          )
        ) : route.view === "review-log" ? (
          <ReviewLogView
            isAdmin={isAdmin}
            onBack={() => navigate({ view: "landing" })}
            chartHref={(folderId, page) => pathFor({ view: "folder", folderId, mode: "imaging", page })}
          />
        ) : (
          <ClientViewContext.Provider value={Boolean(appConfig?.client_view) || isClientCopy()}>
          <FolderViewer
            key={route.folderId}
            folderId={route.folderId}
            initialMode={route.mode}
            initialPage={route.page}
            onBack={() =>
              navigate(route.from ? { view: route.from } : { view: "landing" })
            }
            findNextChart={() =>
              route.start
                ? nextAllocatedRecord([route.folderId]).then((n) => (n.chart ? { id: n.chart, name: n.chart } : null))
                : nextChart(route.folderId, route.from, savedHistoryListParams())
            }
            startFullView={route.start}
            onDecided={
              session?.user.role !== "viewer"
                ? () => {
                    // 2027-01-01 (user): Review Completed -- the next record allocated to the user opens at once
                    // (expanded view); none left: back to History.
                    void nextAllocatedRecord([route.folderId])
                      .then((n) =>
                        navigate(
                          n.chart
                            ? { view: "folder", folderId: n.chart, mode: "imaging", start: true }
                            : { view: "landing" },
                        ),
                      )
                      .catch(() => navigate({ view: "landing" }));
                  }
                : undefined
            }
            onOpenNext={(folderId) =>
              navigate({ view: "folder", folderId, mode: route.mode, from: route.from, start: route.start })
            }
            onBindLeave={(guard) => {
              leaveGuard.current = guard;
            }}
            onModeChange={(mode) =>
              navigate({ view: "folder", folderId: route.folderId, mode, from: route.from })
            }
          />
          </ClientViewContext.Provider>
        )}
      </main>
    </div>
  );
}
