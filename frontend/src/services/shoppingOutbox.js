import { shoppingService } from './api';
import { isNetworkError } from './apiCache';

// Offline shopping list: ticks/unticks and newly added items that couldn't
// reach the server (no reception in the shop) wait here, in localStorage, and
// are sent in order once the connection is back (`flushOutbox`, triggered by
// the page on load, on the browser's 'online' event, and after every change).
//
// - Ticks are sent as an explicit state ("completed = true/false", see
//   shoppingService.setCompleted), never as a toggle -- replaying a toggle
//   could undo the other person's tick. Only the latest state per item is kept.
// - New items carry a client_uuid, so a create that did reach the server but
//   whose answer got lost is not added twice when replayed.
// - Each change keeps the time it happened, so the purchase history gets the
//   day of the actual tick, not of the sync.
// Editing and deleting stay online-only.
//
// Ops: { type: 'complete', id, completed, at }
//      { type: 'create', clientUuid, listId, item: {title, quantity, unit}, completed, at }

const KEY = 'shoppingOutbox';
const CHANGED = 'outbox:changed';

function load() {
  try {
    return JSON.parse(localStorage.getItem(KEY) || '[]');
  } catch {
    return [];
  }
}

function save(ops) {
  try {
    if (ops.length) localStorage.setItem(KEY, JSON.stringify(ops));
    else localStorage.removeItem(KEY);
  } catch {
    // Storage blocked: the change only lives on screen until the next reload.
  }
  window.dispatchEvent(new Event(CHANGED));
}

export const pendingOps = () => load();

export function clearOutbox() {
  save([]);
}

export function newClientUuid() {
  if (typeof crypto !== 'undefined' && crypto.randomUUID) return crypto.randomUUID();
  // Fallback (non-secure context): RFC 4122 v4 from Math.random.
  return 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, (c) => {
    const r = (Math.random() * 16) | 0;
    return (c === 'x' ? r : (r & 0x3) | 0x8).toString(16);
  });
}

// Id shown on screen for an item that only exists in the outbox so far.
export const pendingItemId = (clientUuid) => `pending:${clientUuid}`;
export const isPendingItemId = (id) => typeof id === 'string' && id.startsWith('pending:');

export function queueComplete(id, completed) {
  const at = new Date().toISOString();
  const ops = load();
  if (isPendingItemId(id)) {
    // Not on the server yet: the state travels with its create.
    const create = ops.find((op) => op.type === 'create' && pendingItemId(op.clientUuid) === id);
    if (create) Object.assign(create, { completed, at });
  } else {
    const rest = ops.filter((op) => !(op.type === 'complete' && op.id === id));
    rest.push({ type: 'complete', id, completed, at });
    save(rest);
    return;
  }
  save(ops);
}

export function queueCreate(listId, item, clientUuid) {
  save([...load(), {
    type: 'create', clientUuid, listId, item, completed: false, at: new Date().toISOString(),
  }]);
}

// Removing an item that was only added offline: just drop it from the queue.
export function dropPendingItem(id) {
  save(load().filter((op) => !(op.type === 'create' && pendingItemId(op.clientUuid) === id)));
}

// The server's items with the queued changes laid on top -- what the page shows.
export function applyOutbox(items, listId) {
  const ops = load();
  if (!ops.length) return items;
  const completedById = new Map(ops.filter((op) => op.type === 'complete').map((op) => [op.id, op.completed]));
  const shown = items.map((item) => (completedById.has(item.id)
    ? { ...item, is_completed: completedById.get(item.id), pending: true }
    : item));
  const created = ops
    .filter((op) => op.type === 'create' && op.listId === listId)
    .map((op) => ({
      id: pendingItemId(op.clientUuid),
      shopping_list: op.listId,
      title: op.item.title,
      quantity: op.item.quantity,
      unit: op.item.unit,
      category: null, // resolved by the server once synced
      is_completed: op.completed,
      pending: true,
    }));
  return [...created, ...shown];
}

let flushing = null;

// Sends the queued changes in order. Stops at the first network error (still
// offline -- try again later); drops an op the server rejects (e.g. the item
// was deleted meanwhile), so one bad op can't block the rest forever.
// Resolves to true if anything was sent.
export function flushOutbox() {
  if (flushing) return flushing;
  flushing = (async () => {
    let sent = false;
    for (;;) {
      const [op] = load();
      if (!op) break;
      try {
        if (op.type === 'create') {
          const res = await shoppingService.create({
            shopping_list: op.listId,
            title: op.item.title,
            quantity: op.item.quantity,
            unit: op.item.unit,
            client_uuid: op.clientUuid,
          });
          if (op.completed) await shoppingService.setCompleted(res.data.id, true, op.at);
        } else {
          await shoppingService.setCompleted(op.id, op.completed, op.at);
        }
      } catch (error) {
        if (isNetworkError(error)) break;
        console.error('Dropping a queued shopping change the server rejected:', error);
      }
      // Remove exactly this op (the queue may have changed meanwhile).
      save(load().filter((o) => !(o.at === op.at && o.type === op.type && (o.id === op.id) && o.clientUuid === op.clientUuid)));
      sent = true;
    }
    return sent;
  })().finally(() => { flushing = null; });
  return flushing;
}

export const OUTBOX_CHANGED_EVENT = CHANGED;
