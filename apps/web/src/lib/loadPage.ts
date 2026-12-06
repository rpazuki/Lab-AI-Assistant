import { appPath } from "@/lib/config";

/**
 * Go to a page of this app with a full page load, not a client transition.
 *
 * After signing in or out the session cookie has changed, and the client router
 * may still hold what it fetched before: a page prefetched while signed out is
 * cached as the redirect to the sign-in page, so a client transition to it after
 * signing in lands back on the sign-in form. A full load asks the server again,
 * with the new cookie, and keeps nothing of the previous session's pages.
 */
export function loadPage(path: string): void {
  window.location.assign(appPath(path));
}
