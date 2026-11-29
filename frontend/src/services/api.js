import axios from 'axios';
import { installApiCache, clearApiCache } from './apiCache';

const API_URL = import.meta.env.VITE_API_URL || 'http://localhost:8000/api';

const api = axios.create({
  baseURL: API_URL,
  headers: {
    'Content-Type': 'application/json',
  },
});
installApiCache(api);

api.interceptors.request.use((config) => {
  const token = localStorage.getItem('access_token');
  if (token) {
    config.headers.Authorization = `Bearer ${token}`;
  }
  return config;
});

const endSession = () => {
  clearApiCache();
  localStorage.removeItem('access_token');
  localStorage.removeItem('refresh_token');
  window.location.href = '/login';
};

// One refresh at a time: when the access token has expired, a page usually
// fires several requests at once, and they must all wait for the same new
// token instead of each spending the refresh token.
let refreshInFlight = null;

function refreshAccessToken() {
  const refresh = localStorage.getItem('refresh_token');
  if (!refresh) return Promise.reject(new Error('No refresh token'));
  // Plain axios (not `api`) so this call can't trigger the interceptor below.
  return axios.post(`${API_URL}/auth/token/refresh/`, { refresh }).then((response) => {
    localStorage.setItem('access_token', response.data.access);
    // The server rotates the refresh token on every use -- keep the new one,
    // that's what makes the session slide forward for as long as the app is used.
    if (response.data.refresh) localStorage.setItem('refresh_token', response.data.refresh);
    return response.data.access;
  });
}

api.interceptors.response.use(
  (response) => response,
  async (error) => {
    const original = error.config;
    // Login / refresh calls answer 401 for bad credentials -- that's for the
    // login page to show, not a reason to refresh or log out.
    const isAuthCall = original?.url?.startsWith('/auth/');
    if (error.response?.status !== 401 || !original || isAuthCall) return Promise.reject(error);

    if (!original._retried) {
      original._retried = true;
      try {
        refreshInFlight = refreshInFlight || refreshAccessToken().finally(() => { refreshInFlight = null; });
        const token = await refreshInFlight;
        original.headers.Authorization = `Bearer ${token}`;
        return api(original);
      } catch {
        // The refresh token is gone or expired (or the server said no).
      }
    }
    endSession();
    return Promise.reject(error);
  }
);

export const authService = {
  login: (username, password) =>
    api.post('/auth/token/', { username, password }),
  refresh: (refresh) =>
    api.post('/auth/token/refresh/', { refresh }),
  getMe: () => api.get('/users/me/'),
};

export const shoppingListService = {
  getAll: () => api.get('/shopping-lists/'),
  create: (data) => api.post('/shopping-lists/', data),
  update: (id, data) => api.patch(`/shopping-lists/${id}/`, data),
  delete: (id) => api.delete(`/shopping-lists/${id}/`),
  clearCompleted: (id) => api.post(`/shopping-lists/${id}/clear-completed/`),
  addIngredients: (id, lines, entries) => api.post(`/shopping-lists/${id}/add-ingredients/`, {
    lines, ...(entries?.length ? { entries } : {}),
  }),
};

export const purchaseService = {
  getAll: (params) => api.get('/purchases/', { params }),
  summary: (params) => api.get('/purchases/summary/', { params }),
};

export const shoppingService = {
  getAll: (listId) => api.get('/shopping/', { params: { list: listId } }),
  create: (data) => api.post('/shopping/', data),
  update: (id, data) => api.patch(`/shopping/${id}/`, data),
  delete: (id) => api.delete(`/shopping/${id}/`),
  toggle: (id) => api.post('/shopping/toggle_completed/', { id }),
};

export const recipeService = {
  getAll: (params) => api.get('/recipes/', { params }),
  get: (id) => api.get(`/recipes/${id}/`),
  create: (data) => api.post('/recipes/', data),
  update: (id, data) => api.patch(`/recipes/${id}/`, data),
  delete: (id) => api.delete(`/recipes/${id}/`),
  rate: (id, score) => api.post(`/recipes/${id}/rate/`, { score }),
  clearRating: (id) => api.delete(`/recipes/${id}/rate/`),
  shoppingLines: (id, servings) => api.get(`/recipes/${id}/shopping-lines/`, { params: { servings } }),
};

export const recipeImportService = {
  fromImages: (images) => api.post('/recipes/import/', { mode: 'photo', images }),
  fromText: (text) => api.post('/recipes/import/', { mode: 'text', text }),
  fromUrl: (url) => api.post('/recipes/import/', { mode: 'url', url }),
  fromSocialUrl: (url) => api.post('/recipes/import/', { mode: 'social', url }),
};

// Small config-editable lookup tables share one CRUD shape.
const lookupService = (path) => ({
  getAll: (params) => api.get(`/${path}/`, { params }),
  create: (data) => api.post(`/${path}/`, data),
  update: (id, data) => api.patch(`/${path}/${id}/`, data),
  delete: (id) => api.delete(`/${path}/${id}/`),
});

// Fetches every page of a paginated list (the API returns 100 items per page).
export const fetchAllPages = async (service, params = {}) => {
  const results = [];
  let page = 1;
  for (;;) {
    const response = await service.getAll({ ...params, page });
    results.push(...(response.data.results || []));
    if (!response.data.next) return results;
    page += 1;
  }
};

export const mealEventService = {
  getAll: (params) => api.get('/meal-events/', { params }),
  create: (data) => api.post('/meal-events/', data),
  delete: (id) => api.delete(`/meal-events/${id}/`),
};

export const unitService = lookupService('units');
export const ingredientService = {
  ...lookupService('ingredients'),
  // One Claude call over the whole catalogue -- can take a minute or two.
  duplicateSuggestions: () => api.post('/ingredients/duplicate-suggestions/', null, { timeout: 240000 }),
  merge: (data) => api.post('/ingredients/merge/', data),
  dismissSuggestion: (ids) => api.post('/ingredients/dismiss-suggestion/', { ids }),
  // id + title of the recipes using this ingredient, A-Z.
  recipes: (id) => api.get(`/ingredients/${id}/recipes/`),
};
export const ingredientAliasService = {
  delete: (id) => api.delete(`/ingredient-aliases/${id}/`),
};
export const ingredientCategoryService = lookupService('ingredient-categories');
export const labelService = lookupService('labels');
export const mealCategoryService = lookupService('meal-categories');

export const taskDefinitionService = {
  getAll: () => api.get('/task-definitions/'),
  create: (data) => api.post('/task-definitions/', data),
  update: (id, data) => api.patch(`/task-definitions/${id}/`, data),
  delete: (id, confirm = false) =>
    api.delete(`/task-definitions/${id}/`, confirm ? { params: { confirm: true } } : undefined),
};

export const taskInstanceService = {
  getRange: (start, end) => api.get('/task-instances/', { params: { start, end } }),
  create: (data) => api.post('/task-instances/', data),
  reassign: (id, assignedTo) => api.post(`/task-instances/${id}/reassign/`, { assigned_to: assignedTo }),
  snooze: (id) => api.post(`/task-instances/${id}/snooze/`),
  skip: (id) => api.post(`/task-instances/${id}/skip/`),
  reopen: (id) => api.post(`/task-instances/${id}/reopen/`),
  postpone: (id, scheduledDate) => api.post(`/task-instances/${id}/postpone/`, { scheduled_date: scheduledDate, is_in_backlog: false }),
  moveToBacklog: (id) => api.post(`/task-instances/${id}/postpone/`, { is_in_backlog: true }),
  complete: (id) => api.post(`/task-instances/${id}/complete/`),
  delete: (id) => api.delete(`/task-instances/${id}/`),
};

export const memberService = {
  getAll: () => api.get('/members/'),
  getMe: () => api.get('/members/me/'),
  update: (id, data) => api.patch(`/members/${id}/`, data),
  uploadAvatar: (id, file) => {
    const formData = new FormData();
    formData.append('avatar', file);
    return api.patch(`/members/${id}/`, formData, { headers: { 'Content-Type': 'multipart/form-data' } });
  },
  deleteAvatar: (id) => api.delete(`/members/${id}/avatar/`),
};

export const householdSettingsService = {
  get: () => api.get('/household-settings/'),
  update: (data) => api.patch('/household-settings/', data),
};

export const notificationPreferenceService = {
  getAll: () => api.get('/notification-preferences/'),
  update: (prefs) => api.patch('/notification-preferences/', prefs),
};

export const notificationTestService = {
  sendTestEmail: () => api.post('/notifications/test-email/'),
  sendTestPush: () => api.post('/notifications/test-push/'),
};

export const serviceStatusService = {
  get: () => api.get('/service-status/'),
};

export const apiUsageService = {
  get: () => api.get('/api-usage/'),
};

export const pushSubscriptionService = {
  getVapidPublicKey: () => api.get('/vapid-public-key/'),
  // subscription.toJSON() already gives keys as base64url strings, matching
  // what pywebpush expects server-side -- no manual re-encoding needed.
  subscribe: (subscription, deviceLabel) => {
    const json = subscription.toJSON();
    return api.post('/push-subscriptions/', {
      endpoint: json.endpoint,
      p256dh_key: json.keys.p256dh,
      auth_key: json.keys.auth,
      device_label: deviceLabel,
    });
  },
};

export const voucherService = {
  getAll: () => api.get('/vouchers/'),
  create: (data) => api.post('/vouchers/', data),
  update: (id, data) => api.patch(`/vouchers/${id}/`, data),
  delete: (id) => api.delete(`/vouchers/${id}/`),
  redeem: (id, amountUsed) => api.post(`/vouchers/${id}/redeem/`, { amount_used: amountUsed }),
  toggleArchived: (id) => api.post(`/vouchers/${id}/toggle-archived/`),
};

export const cookingPlanEntryService = {
  getRange: (start, end) => api.get('/cooking-plan-entries/', { params: { start, end } }),
  create: (data) => api.post('/cooking-plan-entries/', data),
  update: (id, data) => api.patch(`/cooking-plan-entries/${id}/`, data),
  delete: (id) => api.delete(`/cooking-plan-entries/${id}/`),
  finalize: (start, end) => api.post('/cooking-plan-entries/finalize/', { start, end }),
  shoppingPreview: (start, end) => api.get('/cooking-plan-entries/shopping-preview/', { params: { start, end } }),
};

export const cookingPlanConfigService = {
  get: () => api.get('/cooking-plan-config/'),
  update: (data) => api.patch('/cooking-plan-config/', data),
};

export const cookingSuggestionService = {
  get: (mealCategoryId, excludeRecipeIds = [], seed) => api.get('/cooking-suggestions/', {
    params: { meal: mealCategoryId, exclude: excludeRecipeIds.join(','), seed },
  }),
};

export const packingListService = {
  getAll: () => api.get('/packing-lists/'),
  create: (data) => api.post('/packing-lists/', data),
  update: (id, data) => api.patch(`/packing-lists/${id}/`, data),
  delete: (id) => api.delete(`/packing-lists/${id}/`),
  addParticipant: (id, userId) => api.post(`/packing-lists/${id}/add-participant/`, { user_id: userId }),
  removeParticipant: (id, userId) => api.post(`/packing-lists/${id}/remove-participant/`, { user_id: userId }),
  addBucket: (id, bucketId, extra = {}) => api.post(`/packing-lists/${id}/add-bucket/`, { bucket_id: bucketId, ...extra }),
  toggleArchived: (id) => api.post(`/packing-lists/${id}/toggle-archived/`),
  copy: (id, data) => api.post(`/packing-lists/${id}/copy/`, data),
};

export const packingItemService = {
  getByList: (listId) => api.get('/packing-items/', { params: { list: listId } }),
  create: (data) => api.post('/packing-items/', data),
  update: (id, data) => api.patch(`/packing-items/${id}/`, data),
  delete: (id) => api.delete(`/packing-items/${id}/`),
};

export const packingBucketService = lookupService('packing-buckets');

export const packingBucketItemService = {
  getByBucket: (bucketId) => api.get('/packing-bucket-items/', { params: { bucket: bucketId } }),
  create: (data) => api.post('/packing-bucket-items/', data),
  update: (id, data) => api.patch(`/packing-bucket-items/${id}/`, data),
  delete: (id) => api.delete(`/packing-bucket-items/${id}/`),
};

export const analyticsService = {
  get: (start, end) => api.get('/analytics/', { params: { start, end } }),
};

export const googleCalendarService = {
  getStatus: () => api.get('/google-calendar/'),
  getConnectUrl: () => api.get('/google-calendar/connect-url/'),
  setSyncEnabled: (syncEnabled) => api.patch('/google-calendar/', { sync_enabled: syncEnabled }),
  setCalendarId: (calendarId) => api.patch('/google-calendar/', { calendar_id: calendarId }),
  disconnect: () => api.delete('/google-calendar/'),
  getCalendars: () => api.get('/google-calendar/calendars/'),
  syncNow: () => api.post('/google-calendar/sync-now/'),
};

export const calendarEventService = {
  getRange: (start, end) => api.get('/calendar-events/', { params: { start, end } }),
};

export default api;
