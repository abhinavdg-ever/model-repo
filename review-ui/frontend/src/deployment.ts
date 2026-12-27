/** Deployment versions (2026-12-27, user): on Cosmos every DEPLOYMENT_VERSION keeps its own output. This browser
 * reads the latest by default, or a chosen version, and can leave versions out (a chart shows its latest version
 * not left out). Sent on every API call as X-Deployment / X-Deployment-Exclude. Postgres keeps no versions. */

export type DeploymentInfo = {
  enabled: boolean;
  versions: string[];
  selected: string;
  excluded: string[];
};

export type DeploymentChoice = { version: string; exclude: string[] };

const KEY = "review-ui.deployment";
export const LATEST = "latest";

export function readDeploymentChoice(): DeploymentChoice {
  try {
    const saved = JSON.parse(localStorage.getItem(KEY) || "null");
    if (saved && typeof saved.version === "string" && Array.isArray(saved.exclude)) {
      return { version: saved.version, exclude: saved.exclude.filter((v: unknown) => typeof v === "string") };
    }
  } catch {
    /* unreadable: latest */
  }
  return { version: LATEST, exclude: [] };
}

export function writeDeploymentChoice(choice: DeploymentChoice): void {
  try {
    if (choice.version === LATEST && choice.exclude.length === 0) localStorage.removeItem(KEY);
    else localStorage.setItem(KEY, JSON.stringify(choice));
  } catch {
    /* private window: the choice lasts for this page only */
  }
}

/** The headers for an API call; none for latest with nothing left out. */
export function deploymentHeaders(): Record<string, string> {
  const { version, exclude } = readDeploymentChoice();
  return {
    ...(version !== LATEST ? { "X-Deployment": version } : {}),
    ...(exclude.length ? { "X-Deployment-Exclude": exclude.join(",") } : {}),
  };
}
