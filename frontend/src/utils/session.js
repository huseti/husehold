import { clearApiCache, clearOfflineData } from '../services/apiCache';
import { clearOutbox } from '../services/shoppingOutbox';

// Log out on this device: forget the tokens and everything cached for this user.
export function logout(navigate) {
  clearApiCache();
  clearOfflineData();
  clearOutbox();
  localStorage.removeItem('access_token');
  localStorage.removeItem('refresh_token');
  navigate('/login');
}
