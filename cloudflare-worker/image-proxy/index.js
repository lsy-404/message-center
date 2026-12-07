import { imageFailure, loadRemoteImage } from "./fetch-image.js";

// Reachable only through the main worker's service binding; it has no route, so the main worker has already authorised the URL.
export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);
    if (url.pathname !== "/i") return imageFailure(404);
    if (request.method !== "GET") return imageFailure(405);
    return loadRemoteImage(url.searchParams.get("u") || "", ctx);
  },
};
