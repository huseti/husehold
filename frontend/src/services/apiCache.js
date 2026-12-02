import axios from 'axios';
import { useEffect, useRef } from 'react';

// Stale-while-revalidate for GET requests, so switching pages is instant:
// a GET that was answered before resolves right away with the last answer,
// while the same request runs again in the background. When that brings
// different data, an 'api:revalidated' event goes out and pages that use
// useRevalidate() reload -- which then hits the now-fresh cache.
//
// Any successful write (POST/PUT/PATCH/DELETE) empties the cache, so a page
// that reloads after its own change always gets fresh data from the server.
// In-memory only: a full page reload starts empty.
//
// Offline fallback: the answers the shopping list needs (lists, items, units,
// categories, the own profile) are also kept in localStorage, per user. When
// such a GET fails with no answer at all -- offline, the server unreachable --
// the last stored answer is returned instead (statusText 'OK (offline)'), so
// the list still opens in a shop without reception. Server errors (4xx/5xx)
// are never masked. See services/shoppingOutbox.js for the writes.

const FRESH_MS = 2000; // younger entries aren't revalidated again (no request storms)

const cache = new Map(); // key -> { data, status, headers, fetchedAt }
const inFlight = new Map(); // key -> Promise (background revalidations)
// Bumped on every clear: an answer to a request sent before a write must not
// put pre-write data back into the cache.
let generation = 0;

const keyFor = (config) => `${config.url}?${JSON.stringify(config.params || {})}`;
const isCacheable = (config) => (config.method || 'get').toLowerCase() === 'get' && !config.url?.startsWith('/auth/');

export function clearApiCache() {
  cache.clear();
  generation += 1;
}

const OFFLINE_PREFIX = 'offline:';
const OFFLINE_PATHS = ['/shopping-lists/', '/shopping/', '/units/', '/ingredient-categories/', '/members/me/', '/users/me/'];
const isOfflineCacheable = (config) => OFFLINE_PATHS.includes(config.url);

// The logged-in user's id from the access token, so one device shared by two
// people never shows one person the other's stored lists.
function currentUserId() {
  try {
    const token = localStorage.getItem('access_token');
    if (!token) return null;
    const payload = JSON.parse(atob(token.split('.')[1].replace(/-/g, '+').replace(/_/g, '/')));
    return payload.user_id ?? null;
  } catch {
    return null;
  }
}

function offlineKey(key) {
  const userId = currentUserId();
  return userId === null ? null : `${OFFLINE_PREFIX}${userId}:${key}`;
}

function storeOffline(key, response) {
  const storageKey = offlineKey(key);
  if (!storageKey) return;
  try {
    localStorage.setItem(storageKey, JSON.stringify({ data: response.data, savedAt: Date.now() }));
  } catch {
    // Storage full or blocked: offline fallback just isn't available.
  }
}

function loadOffline(key) {
  const storageKey = offlineKey(key);
  if (!storageKey) return null;
  try {
    const raw = localStorage.getItem(storageKey);
    return raw ? JSON.parse(raw) : null;
  } catch {
    return null;
  }
}

// On logout: forget every stored answer on this device.
export function clearOfflineData() {
  try {
    Object.keys(localStorage).filter((k) => k.startsWith(OFFLINE_PREFIX)).forEach((k) => localStorage.removeItem(k));
  } catch {
    // nothing stored / storage blocked
  }
}

// No answer at all (offline, DNS, server down) -- as opposed to an HTTP error.
export const isNetworkError = (error) => Boolean(error) && !error.response;

let notifyScheduled = false;
function notifyRevalidated() {
  // Several requests of one page usually come back together -- one event for all.
  if (notifyScheduled) return;
  notifyScheduled = true;
  setTimeout(() => {
    notifyScheduled = false;
    window.dispatchEvent(new Event('api:revalidated'));
  }, 50);
}

function store(key, response) {
  const previous = cache.get(key);
  cache.set(key, { data: response.data, status: response.status, headers: response.headers, fetchedAt: Date.now() });
  return previous && JSON.stringify(previous.data) !== JSON.stringify(response.data);
}

// Installs the cache on an axios instance. `client` is used for background
// requests so they pass through its interceptors (auth header, token refresh).
export function installApiCache(client) {
  const network = axios.getAdapter(client.defaults.adapter);

  client.defaults.adapter = async (config) => {
    if (!isCacheable(config)) {
      const response = await network(config);
      if (response.status >= 200 && response.status < 300) clearApiCache();
      return response;
    }

    const key = keyFor(config);
    const hit = cache.get(key);

    if (hit && !config.skipCache) {
      if (Date.now() - hit.fetchedAt > FRESH_MS && !inFlight.has(key)) {
        const revalidation = client.request({ method: 'get', url: config.url, params: config.params, skipCache: true })
          .catch(() => {}) // offline or similar: keep showing what we have
          .finally(() => inFlight.delete(key));
        inFlight.set(key, revalidation);
      }
      return { data: hit.data, status: hit.status, statusText: 'OK (cached)', headers: hit.headers, config, request: null };
    }

    const sentInGeneration = generation;
    let response;
    try {
      response = await network(config);
    } catch (error) {
      const stored = isNetworkError(error) && isOfflineCacheable(config) ? loadOffline(key) : null;
      if (!stored) throw error;
      return { data: stored.data, status: 200, statusText: 'OK (offline)', headers: {}, config, request: null };
    }
    if (response.status >= 200 && response.status < 300 && isOfflineCacheable(config)) storeOffline(key, response);
    if (sentInGeneration !== generation) return response;
    if (response.status >= 200 && response.status < 300 && store(key, response) && config.skipCache) {
      notifyRevalidated();
    }
    return response;
  };
}

// Calls `reload` whenever background revalidation brought new data. The
// latest `reload` is always used, so it may close over current state.
export function useRevalidate(reload) {
  const ref = useRef(reload);
  ref.current = reload;
  useEffect(() => {
    const handler = () => ref.current();
    window.addEventListener('api:revalidated', handler);
    return () => window.removeEventListener('api:revalidated', handler);
  }, []);
}
