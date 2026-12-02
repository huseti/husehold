import { useState, useEffect } from 'react';
import { useTranslation } from 'react-i18next';
import { useSearchParams } from 'react-router-dom';
import Navbar from '../components/Navbar';
import {
  householdSettingsService, notificationPreferenceService, pushSubscriptionService, notificationTestService,
  memberService, googleCalendarService, serviceStatusService, apiUsageService,
} from '../services/api';
import { urlBase64ToUint8Array, isPushSupported } from '../utils/push';
import TitleIcon from '../components/TitleIcon';
import { SettingsMenuIcon } from '../components/icons/navIcons';

const NOTIFICATION_TYPES = [
  'task_due_today', 'task_overdue', 'household_planning_due', 'meal_planning_due', 'cooking_today',
  'voucher_expiring_soon', 'packing_trip_tomorrow', 'shopping_purchased', 'shopping_items_added',
  'calendar_sync_failed', 'job_failing',
];

// Cron job health (GET /api/service-status/ -> jobs): dot color per status.
const JOB_STATUS_DOT = {
  ok: 'bg-green-500', failing: 'bg-red-500', stale: 'bg-amber-500', never: 'bg-gray-300', disabled: 'bg-gray-300',
};

const LANGUAGES = [
  { code: 'de', labelKey: 'settings.german' },
  { code: 'en', labelKey: 'settings.english' },
];

const FALLBACK_TIMEZONES = [
  'Europe/Berlin', 'Europe/London', 'Europe/Paris', 'Europe/Madrid', 'Europe/Rome',
  'America/New_York', 'America/Chicago', 'America/Denver', 'America/Los_Angeles',
  'Asia/Tokyo', 'Asia/Shanghai', 'Australia/Sydney', 'UTC',
];

function getTimezoneOptions() {
  if (typeof Intl.supportedValuesOf === 'function') {
    try {
      return Intl.supportedValuesOf('timeZone');
    } catch {
      return FALLBACK_TIMEZONES;
    }
  }
  return FALLBACK_TIMEZONES;
}

// Most calls cost fractions of a cent, so show up to 4 decimals below $1.
function formatUsd(value, locale) {
  const amount = Number(value);
  return new Intl.NumberFormat(locale, {
    style: 'currency', currency: 'USD', minimumFractionDigits: 2, maximumFractionDigits: amount < 1 ? 4 : 2,
  }).format(amount);
}

export default function Settings() {
  const { t, i18n } = useTranslation();
  const [searchParams, setSearchParams] = useSearchParams();
  const [householdName, setHouseholdName] = useState('');
  const [timezoneValue, setTimezoneValue] = useState('Europe/Berlin');
  // Last server state, so an unchanged or emptied name doesn't trigger a save.
  const [savedHousehold, setSavedHousehold] = useState({ household_name: '' });
  const [householdError, setHouseholdError] = useState('');
  const timezoneOptions = getTimezoneOptions();

  const [preferences, setPreferences] = useState([]);
  // null for an account without a household member profile (e.g. admin-only).
  const [member, setMember] = useState(null);
  const [pushDeviceSubscribed, setPushDeviceSubscribed] = useState(false);
  const [pushBusy, setPushBusy] = useState(false);
  const [pushError, setPushError] = useState('');
  const [testEmailStatus, setTestEmailStatus] = useState(null);
  const [testPushStatus, setTestPushStatus] = useState(null);
  const [testEmailBusy, setTestEmailBusy] = useState(false);
  const [testPushBusy, setTestPushBusy] = useState(false);

  const [googleCalendar, setGoogleCalendar] = useState(null);
  const [googleCalendarBusy, setGoogleCalendarBusy] = useState(false);
  const [googleCalendarNotice, setGoogleCalendarNotice] = useState(null);
  const [googleCalendarList, setGoogleCalendarList] = useState(null);
  const [syncNowStatus, setSyncNowStatus] = useState(null);
  const [serviceStatus, setServiceStatus] = useState(null);
  const [apiUsage, setApiUsage] = useState(null);
  const [theme, setTheme] = useState(localStorage.getItem('theme') || 'system');

  const loadGoogleCalendar = () => googleCalendarService.getStatus().then((res) => {
    setGoogleCalendar(res.data);
    if (res.data.is_connected) {
      googleCalendarService.getCalendars().then((calRes) => setGoogleCalendarList(calRes.data)).catch(() => setGoogleCalendarList(null));
    }
    return res.data;
  });

  useEffect(() => {
    householdSettingsService.get().then((res) => {
      setSavedHousehold(res.data);
      setHouseholdName(res.data.household_name);
      setTimezoneValue(res.data.timezone);
    });
    notificationPreferenceService.getAll().then((res) => setPreferences(res.data));
    memberService.getMe().then((res) => setMember(res.data)).catch(() => {});
    loadGoogleCalendar();
    serviceStatusService.get().then((res) => setServiceStatus(res.data)).catch(() => {});
    apiUsageService.get().then((res) => setApiUsage(res.data)).catch(() => {});

    if (isPushSupported()) {
      navigator.serviceWorker.ready.then((registration) =>
        registration.pushManager.getSubscription().then((sub) => setPushDeviceSubscribed(!!sub))
      );
    }
  }, []);

  useEffect(() => {
    const result = searchParams.get('google_calendar');
    if (!result) return;
    setGoogleCalendarNotice(result === 'connected' ? { ok: true } : { ok: false });
    setSearchParams({}, { replace: true });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const handleConnectGoogleCalendar = async () => {
    setGoogleCalendarBusy(true);
    try {
      const { data } = await googleCalendarService.getConnectUrl();
      window.location.href = data.url;
    } catch {
      setGoogleCalendarBusy(false);
      setGoogleCalendarNotice({ ok: false });
    }
  };

  const handleToggleGoogleCalendarSync = async () => {
    setGoogleCalendarBusy(true);
    try {
      await googleCalendarService.setSyncEnabled(!googleCalendar.sync_enabled);
      await loadGoogleCalendar();
    } finally {
      setGoogleCalendarBusy(false);
    }
  };

  const handleThemeChange = (newTheme) => {
    setTheme(newTheme);
    localStorage.setItem('theme', newTheme);
    const isDark = newTheme === 'dark' || (newTheme === 'system' && window.matchMedia('(prefers-color-scheme: dark)').matches);
    if (isDark) {
      document.documentElement.classList.add('dark');
    } else {
      document.documentElement.classList.remove('dark');
    }
  };

  const handleDisconnectGoogleCalendar = async () => {
    if (!window.confirm(t('settings.googleCalendarConfirmDisconnect'))) return;
    setGoogleCalendarBusy(true);
    try {
      await googleCalendarService.disconnect();
      await loadGoogleCalendar();
    } finally {
      setGoogleCalendarBusy(false);
    }
  };

  const handleChangeGoogleCalendarId = async (calendarId) => {
    setGoogleCalendarBusy(true);
    setSyncNowStatus(null);
    try {
      await googleCalendarService.setCalendarId(calendarId);
      await googleCalendarService.syncNow();
      await loadGoogleCalendar();
    } finally {
      setGoogleCalendarBusy(false);
    }
  };

  const handleSyncNow = async () => {
    setGoogleCalendarBusy(true);
    setSyncNowStatus(null);
    try {
      const { data } = await googleCalendarService.syncNow();
      setSyncNowStatus({ ok: true, count: data.synced });
      await loadGoogleCalendar();
    } catch {
      setSyncNowStatus({ ok: false });
      // The failed run was recorded server-side -- reload so the
      // "failing since" / reconnect warning shows up right away.
      await loadGoogleCalendar().catch(() => {});
    } finally {
      setGoogleCalendarBusy(false);
    }
  };

  const handlePreferenceChange = async (notificationType, channel, value) => {
    const updated = preferences.map((pref) =>
      pref.notification_type === notificationType ? { ...pref, [channel]: value } : pref
    );
    setPreferences(updated);
    await notificationPreferenceService.update(updated);
  };

  const handleNotificationLanguageChange = async (code) => {
    const response = await memberService.update(member.id, { notification_language: code });
    setMember(response.data);
  };

  const handleEnablePush = async () => {
    setPushError('');
    setPushBusy(true);
    try {
      const permission = await Notification.requestPermission();
      if (permission !== 'granted') {
        setPushError(t('settings.pushPermissionDenied'));
        return;
      }
      const registration = await navigator.serviceWorker.ready;
      const { data } = await pushSubscriptionService.getVapidPublicKey();
      const subscription = await registration.pushManager.subscribe({
        userVisibleOnly: true,
        applicationServerKey: urlBase64ToUint8Array(data.public_key),
      });
      await pushSubscriptionService.subscribe(subscription, navigator.userAgent.slice(0, 100));
      setPushDeviceSubscribed(true);
    } catch {
      setPushError(t('settings.pushEnableFailed'));
    } finally {
      setPushBusy(false);
    }
  };

  const handleSendTestEmail = async () => {
    setTestEmailBusy(true);
    setTestEmailStatus(null);
    try {
      const { data } = await notificationTestService.sendTestEmail();
      setTestEmailStatus({ ok: true, message: data.detail });
    } catch (err) {
      setTestEmailStatus({ ok: false, message: err.response?.data?.detail || t('settings.testFailed') });
    } finally {
      setTestEmailBusy(false);
    }
  };

  const handleSendTestPush = async () => {
    setTestPushBusy(true);
    setTestPushStatus(null);
    try {
      const { data } = await notificationTestService.sendTestPush();
      setTestPushStatus({ ok: true, message: data.detail });
    } catch (err) {
      setTestPushStatus({ ok: false, message: err.response?.data?.detail || t('settings.testFailed') });
    } finally {
      setTestPushBusy(false);
    }
  };

  const handleLanguageChange = (code) => {
    i18n.changeLanguage(code);
    localStorage.setItem('language', code);
  };

  // Autosave: the name saves when the field is left, the timezone as soon as it changes.
  const saveHouseholdSetting = async (patch) => {
    setHouseholdError('');
    try {
      const res = await householdSettingsService.update(patch);
      setSavedHousehold(res.data);
    } catch (error) {
      console.error('Error saving household settings:', error);
      setHouseholdError(t('settings.householdSaveFailed'));
    }
  };

  const commitHouseholdName = () => {
    const name = householdName.trim();
    if (!name) {
      setHouseholdName(savedHousehold.household_name);
      return;
    }
    if (name !== savedHousehold.household_name) saveHouseholdSetting({ household_name: name });
  };

  return (
    <div className="min-h-screen bg-gray-50">
      <Navbar />

      <main className="max-w-4xl mx-auto px-4 py-8">
        <h2 className="flex items-center gap-2 text-2xl sm:text-3xl font-bold mb-8"><TitleIcon><SettingsMenuIcon /></TitleIcon>{t('settings.title')}</h2>

        <div className="bg-white rounded-xl shadow p-6 mb-8">
          <h3 className="text-lg font-semibold mb-4">{t('settings.household')}</h3>
          <div className="space-y-4">
            <div>
              <label className="block text-xs text-gray-500 mb-1">{t('settings.householdName')}</label>
              <input
                type="text"
                value={householdName}
                onChange={(e) => setHouseholdName(e.target.value)}
                onBlur={commitHouseholdName}
                onKeyDown={(e) => e.key === 'Enter' && e.currentTarget.blur()}
                className="border rounded-lg px-3 py-2 text-sm w-64 max-w-full"
              />
            </div>
            <div>
              <label className="block text-xs text-gray-500 mb-1">{t('settings.timezone')}</label>
              <select
                value={timezoneValue}
                onChange={(e) => { setTimezoneValue(e.target.value); saveHouseholdSetting({ timezone: e.target.value }); }}
                className="border rounded-lg px-3 py-2 text-sm w-64 max-w-full"
              >
                {timezoneOptions.map((tz) => (
                  <option key={tz} value={tz}>{tz}</option>
                ))}
              </select>
              <p className="text-xs text-gray-400 mt-1">{t('settings.timezoneHint')}</p>
            </div>
            {householdError && <p className="text-sm text-red-600">{householdError}</p>}
          </div>
        </div>

        <div className="bg-white dark:bg-gray-800 rounded-xl shadow p-6 mb-8">
          <h3 className="text-lg font-semibold mb-4">{t('settings.language')}</h3>
          <div className="flex flex-wrap gap-2">
            {LANGUAGES.map(({ code, labelKey }) => (
              <button
                key={code}
                onClick={() => handleLanguageChange(code)}
                aria-pressed={i18n.resolvedLanguage === code}
                className={`px-4 py-2 rounded-lg ${i18n.resolvedLanguage === code ? 'btn-primary' : 'btn-secondary'}`}
              >
                {t(labelKey)}
              </button>
            ))}
          </div>
        </div>

        <div className="bg-white dark:bg-gray-800 rounded-xl shadow p-6 mb-8">
          <h3 className="text-lg font-semibold mb-4">Dark Mode</h3>
          <div className="flex flex-wrap gap-2">
            {[
              { value: 'light', label: '☀️ Light' },
              { value: 'dark', label: '🌙 Dark' },
              { value: 'system', label: '🖥️ System' },
            ].map(({ value, label }) => (
              <button
                key={value}
                onClick={() => handleThemeChange(value)}
                aria-pressed={theme === value}
                className={`px-4 py-2 rounded-lg ${theme === value ? 'btn-primary' : 'btn-secondary'}`}
              >
                {label}
              </button>
            ))}
          </div>
        </div>

        <div className="bg-white dark:bg-gray-800 rounded-xl shadow p-6 mb-8">
          <h3 className="text-lg font-semibold mb-4">{t('settings.notifications')}</h3>

          {member && (
            <div className="mb-5">
              <label className="block text-xs text-gray-500 mb-1">{t('settings.notificationLanguage')}</label>
              <select
                value={member.notification_language}
                onChange={(e) => handleNotificationLanguageChange(e.target.value)}
                className="border rounded-lg px-3 py-2 text-sm"
              >
                {LANGUAGES.map(({ code, labelKey }) => (
                  <option key={code} value={code}>{t(labelKey)}</option>
                ))}
              </select>
              <p className="text-xs text-gray-400 mt-1">{t('settings.notificationLanguageHint')}</p>
            </div>
          )}

          <table className="w-full text-sm mb-4">
            <thead>
              <tr className="text-left text-xs text-gray-500">
                <th className="font-normal pb-2">{t('settings.notificationType')}</th>
                <th className="font-normal pb-2 text-center">{t('settings.emailChannel')}</th>
                <th className="font-normal pb-2 text-center">{t('settings.pushChannel')}</th>
              </tr>
            </thead>
            <tbody>
              {NOTIFICATION_TYPES.map((type) => {
                const pref = preferences.find((p) => p.notification_type === type);
                if (!pref) return null;
                return (
                  <tr key={type} className="border-t">
                    <td className="py-2">{t(`settings.notificationTypes.${type}`)}</td>
                    <td className="py-2 text-center">
                      <input
                        type="checkbox"
                        checked={pref.email_enabled}
                        onChange={(e) => handlePreferenceChange(type, 'email_enabled', e.target.checked)}
                      />
                    </td>
                    <td className="py-2 text-center">
                      <input
                        type="checkbox"
                        checked={pref.push_enabled}
                        onChange={(e) => handlePreferenceChange(type, 'push_enabled', e.target.checked)}
                      />
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>

          <p className="text-xs text-gray-400 mb-3">{t('settings.pushIosHint')}</p>

          {isPushSupported() ? (
            pushDeviceSubscribed ? (
              <p className="text-sm text-green-600">{t('settings.pushEnabledOnDevice')}</p>
            ) : (
              <div>
                <button
                  onClick={handleEnablePush}
                  disabled={pushBusy}
                  className="btn btn-md btn-primary text-white hover:btn-primary disabled:opacity-50"
                >
                  {pushBusy ? t('settings.pushEnabling') : t('settings.enablePushOnDevice')}
                </button>
                {pushError && <p className="text-sm text-red-600 mt-2">{pushError}</p>}
              </div>
            )
          ) : (
            <p className="text-sm text-gray-400">{t('settings.pushNotSupported')}</p>
          )}

          <div className="flex flex-wrap items-center gap-3 mt-4 pt-4 border-t">
            <button
              onClick={handleSendTestEmail}
              disabled={testEmailBusy}
              className="btn btn-md btn-secondary text-gray-700 hover:bg-gray-300 disabled:opacity-50 text-sm"
            >
              {testEmailBusy ? t('settings.testSending') : t('settings.sendTestEmail')}
            </button>
            <button
              onClick={handleSendTestPush}
              disabled={testPushBusy}
              className="btn btn-md btn-secondary text-gray-700 hover:bg-gray-300 disabled:opacity-50 text-sm"
            >
              {testPushBusy ? t('settings.testSending') : t('settings.sendTestPush')}
            </button>
          </div>
          {testEmailStatus && (
            <p className={`text-sm mt-2 ${testEmailStatus.ok ? 'text-green-600' : 'text-red-600'}`}>
              {testEmailStatus.message}
            </p>
          )}
          {testPushStatus && (
            <p className={`text-sm mt-2 ${testPushStatus.ok ? 'text-green-600' : 'text-red-600'}`}>
              {testPushStatus.message}
            </p>
          )}
        </div>

        <div className="bg-white rounded-xl shadow p-6 mb-8">
          <h3 className="text-lg font-semibold mb-4">{t('settings.googleCalendar')}</h3>
          <p className="text-sm text-gray-500 mb-4">{t('settings.googleCalendarHint')}</p>

          {googleCalendarNotice && (
            <p className={`text-sm mb-4 ${googleCalendarNotice.ok ? 'text-green-600' : 'text-red-600'}`}>
              {t(googleCalendarNotice.ok ? 'settings.googleCalendarConnected' : 'settings.googleCalendarFailed')}
            </p>
          )}

          {googleCalendar && (
            googleCalendar.is_connected ? (
              <div className="space-y-3">
                {googleCalendarList && (
                  <div>
                    <label className="block text-xs text-gray-500 mb-1">{t('settings.googleCalendarWhich')}</label>
                    <select
                      value={googleCalendar.calendar_id}
                      disabled={googleCalendarBusy}
                      onChange={(e) => handleChangeGoogleCalendarId(e.target.value)}
                      className="border rounded-lg px-3 py-2 text-sm w-full max-w-sm"
                    >
                      {googleCalendarList.map((cal) => (
                        <option key={cal.id} value={cal.id}>{cal.summary}{cal.primary ? ` (${t('settings.googleCalendarPrimary')})` : ''}</option>
                      ))}
                    </select>
                  </div>
                )}
                <label className="flex items-center gap-2 text-sm">
                  <input
                    type="checkbox"
                    checked={googleCalendar.sync_enabled}
                    disabled={googleCalendarBusy}
                    onChange={handleToggleGoogleCalendarSync}
                  />
                  {t('settings.googleCalendarSyncEnabled')}
                </label>
                {googleCalendar.failing_since && (
                  <div className="rounded-lg border border-red-200 bg-red-50 p-3 text-sm text-red-700">
                    <p>
                      {t('settings.googleCalendarFailingSince', {
                        time: new Date(googleCalendar.failing_since).toLocaleString(i18n.resolvedLanguage),
                      })}
                      {' '}
                      {googleCalendar.needs_reconnect && t('settings.googleCalendarNeedsReconnect')}
                    </p>
                    {googleCalendar.needs_reconnect && (
                      <button
                        onClick={handleConnectGoogleCalendar}
                        disabled={googleCalendarBusy}
                        className="btn btn-sm btn-primary text-white mt-2 disabled:opacity-50"
                      >
                        {googleCalendarBusy ? t('settings.googleCalendarConnecting') : t('settings.googleCalendarReconnect')}
                      </button>
                    )}
                  </div>
                )}
                <p className="text-xs text-gray-400">
                  {googleCalendar.last_synced_at
                    ? t('settings.googleCalendarLastSynced', { time: new Date(googleCalendar.last_synced_at).toLocaleString(i18n.resolvedLanguage) })
                    : t('settings.googleCalendarNotSyncedYet')}
                </p>
                <div className="flex items-center gap-3">
                  <button
                    onClick={handleSyncNow}
                    disabled={googleCalendarBusy}
                    className="btn btn-sm btn-secondary text-gray-700 hover:bg-gray-300 disabled:opacity-50"
                  >
                    {t('settings.googleCalendarSyncNow')}
                  </button>
                  <button
                    onClick={handleDisconnectGoogleCalendar}
                    disabled={googleCalendarBusy}
                    className="text-sm text-red-600 hover:underline disabled:opacity-50"
                  >
                    {t('settings.googleCalendarDisconnect')}
                  </button>
                </div>
                {syncNowStatus && (
                  <p className={`text-sm ${syncNowStatus.ok ? 'text-green-600' : 'text-red-600'}`}>
                    {syncNowStatus.ok
                      ? t('settings.googleCalendarSyncNowResult', { count: syncNowStatus.count })
                      : t('settings.googleCalendarSyncNowFailed')}
                  </p>
                )}
              </div>
            ) : (
              <button
                onClick={handleConnectGoogleCalendar}
                disabled={googleCalendarBusy}
                className="btn btn-md btn-primary text-white hover:btn-primary disabled:opacity-50"
              >
                {googleCalendarBusy ? t('settings.googleCalendarConnecting') : t('settings.googleCalendarConnectButton')}
              </button>
            )
          )}
        </div>

        <div className="bg-white rounded-xl shadow p-6 mb-8">
          <h3 className="text-lg font-semibold mb-4">{t('settings.serviceStatus')}</h3>
          <p className="text-sm text-gray-500 mb-4">{t('settings.serviceStatusHint')}</p>
          {serviceStatus && (
            <ul className="space-y-3">
              <li className="flex items-start gap-3">
                <span className={`mt-1.5 w-2.5 h-2.5 rounded-full flex-shrink-0 ${serviceStatus.email.configured ? 'bg-green-500' : 'bg-gray-300'}`} />
                <div>
                  <p className="text-sm font-medium">{t('settings.serviceEmail')}</p>
                  <p className="text-xs text-gray-500">
                    {serviceStatus.email.configured
                      ? t('settings.serviceEmailConfigured', { host: serviceStatus.email.host })
                      : t('settings.serviceEmailNotConfigured')}
                  </p>
                </div>
              </li>
              <li className="flex items-start gap-3">
                <span className={`mt-1.5 w-2.5 h-2.5 rounded-full flex-shrink-0 ${serviceStatus.web_push.configured ? 'bg-green-500' : 'bg-gray-300'}`} />
                <div>
                  <p className="text-sm font-medium">{t('settings.serviceWebPush')}</p>
                  <p className="text-xs text-gray-500">
                    {serviceStatus.web_push.configured ? t('settings.serviceWebPushConfigured') : t('settings.serviceWebPushNotConfigured')}
                  </p>
                </div>
              </li>
              <li className="flex items-start gap-3">
                <span className={`mt-1.5 w-2.5 h-2.5 rounded-full flex-shrink-0 ${serviceStatus.shopping_categorization.configured ? 'bg-green-500' : 'bg-gray-300'}`} />
                <div>
                  <p className="text-sm font-medium">{t('settings.serviceCategorization')}</p>
                  <p className="text-xs text-gray-500">
                    {serviceStatus.shopping_categorization.configured
                      ? t('settings.serviceCategorizationConfigured')
                      : t('settings.serviceCategorizationNotConfigured')}
                  </p>
                </div>
              </li>
              <li className="flex items-start gap-3">
                <span className={`mt-1.5 w-2.5 h-2.5 rounded-full flex-shrink-0 ${serviceStatus.social_import.configured && serviceStatus.social_import.ffmpeg_available ? 'bg-green-500' : 'bg-gray-300'}`} />
                <div>
                  <p className="text-sm font-medium">{t('settings.serviceSocialImport')}</p>
                  <p className="text-xs text-gray-500">
                    {!serviceStatus.social_import.configured
                      ? t('settings.serviceSocialImportNotConfigured')
                      : !serviceStatus.social_import.ffmpeg_available
                        ? t('settings.serviceSocialImportMissingFfmpeg')
                        : t('settings.serviceSocialImportConfigured')}
                  </p>
                </div>
              </li>
              {(serviceStatus.jobs || []).map((job) => {
                const when = (iso) => new Date(iso).toLocaleString(i18n.resolvedLanguage);
                return (
                  <li key={job.name} className="flex items-start gap-3">
                    <span className={`mt-1.5 w-2.5 h-2.5 rounded-full flex-shrink-0 ${JOB_STATUS_DOT[job.status] || 'bg-gray-300'}`} />
                    <div>
                      <p className="text-sm font-medium">{t(`settings.job.${job.name}`)}</p>
                      <p className={`text-xs ${job.status === 'failing' ? 'text-red-600' : job.status === 'stale' ? 'text-amber-700' : 'text-gray-500'}`}>
                        {job.status === 'ok' && t('settings.jobStatus.ok', { time: when(job.last_succeeded_at) })}
                        {job.status === 'failing' && t('settings.jobStatus.failing', { time: when(job.failing_since), error: job.last_error || '?' })}
                        {job.status === 'stale' && t('settings.jobStatus.stale', { time: when(job.last_succeeded_at) })}
                        {job.status === 'never' && t('settings.jobStatus.never')}
                        {job.status === 'disabled' && t('settings.jobStatus.disabled')}
                      </p>
                    </div>
                  </li>
                );
              })}
            </ul>
          )}
        </div>

        <div className="bg-white rounded-xl shadow p-6 mb-8">
          <h3 className="text-lg font-semibold mb-4">{t('settings.apiUsage')}</h3>
          <p className="text-sm text-gray-500 mb-4">
            {apiUsage?.tracking_since
              ? t('settings.apiUsageHintSince', { date: new Date(apiUsage.tracking_since).toLocaleDateString(i18n.resolvedLanguage) })
              : t('settings.apiUsageHint')}
          </p>
          {apiUsage && (
            <table className="w-full text-sm">
              <thead>
                <tr className="text-left text-xs text-gray-500">
                  <th className="font-medium pb-2">{t('settings.apiUsageProvider')}</th>
                  <th className="font-medium pb-2 text-right">{t('settings.apiUsageThisMonth')}</th>
                  <th className="font-medium pb-2 text-right">{t('settings.apiUsageTotal')}</th>
                </tr>
              </thead>
              <tbody>
                {apiUsage.providers.map((p) => (
                  <tr key={p.provider} className="border-t">
                    <td className="py-2 font-medium">{t(`settings.apiUsageProviders.${p.provider}`)}</td>
                    {[p.this_month, p.total].map((period, index) => (
                      <td key={index} className="py-2 text-right tabular-nums">
                        {formatUsd(period.cost_usd, i18n.resolvedLanguage)}
                        <span className="block text-xs text-gray-500">{t('settings.apiUsageCalls', { count: period.calls })}</span>
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      </main>
    </div>
  );
}
