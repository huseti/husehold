import { useRef } from 'react';
import { createPortal } from 'react-dom';
import { useTranslation } from 'react-i18next';
import TaskIcon from './icons/taskIcons';
import { memberService } from '../services/api';
import { resizeAvatarFile } from '../utils/imageResize';
import { useSheetDismiss } from '../hooks/useSheetDismiss';

// Opened from the account menu's "Edit Image" item -- shows the current
// photo a bit larger, lets you delete it (hover reveals a trash overlay,
// reverting to the initials/color fallback) or upload a new one.
export default function AvatarPreviewModal({ member, onClose, onChanged }) {
  const { t } = useTranslation();
  const sheetRef = useSheetDismiss(onClose);
  const fileInputRef = useRef(null);

  const handleDelete = async () => {
    const res = await memberService.deleteAvatar(member.id);
    onChanged(res.data);
  };

  const handleUploadClick = () => fileInputRef.current?.click();

  const handleFileChange = async (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    const res = await memberService.uploadAvatar(member.id, await resizeAvatarFile(file));
    onChanged(res.data);
    e.target.value = '';
  };

  const initials = member?.user?.username?.[0]?.toUpperCase() || '?';

  // Portal into <body>: opened from inside the navbar / bottom bar, whose
  // backdrop-filter would otherwise become the box this fixed overlay is
  // positioned in (it showed up squeezed into the 65px navbar).
  return createPortal(
    <div
      className="modal-backdrop fixed inset-0 bg-black/50 flex items-center justify-center z-50 p-4"
      onClick={onClose}
    >
      <div
        ref={sheetRef}
        className="modal-panel bg-white rounded-xl shadow-xl p-6 flex flex-col items-center gap-4"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="group relative h-40 w-40 rounded-full overflow-hidden border-4 border-gray-100">
          {member.avatar ? (
            <>
              <img src={member.avatar} alt={member.user.username} className="h-full w-full object-cover" />
              <button
                onClick={handleDelete}
                title={t('common.removeImage')}
                className="absolute inset-0 flex items-center justify-center bg-black/60 text-white opacity-0 group-hover:opacity-100 transition-opacity"
              >
                <TaskIcon icon="trash" className="text-2xl" />
                <span className="sr-only">{t('common.removeImage')}</span>
              </button>
            </>
          ) : (
            <div
              className="h-full w-full flex items-center justify-center text-white text-5xl font-semibold"
              style={{ backgroundColor: member.color_hex }}
            >
              {initials}
            </div>
          )}
        </div>

        <p className="text-sm font-medium text-gray-700">{member.user?.username}</p>

        <div className="flex gap-2">
          <button
            onClick={handleUploadClick}
            className="btn btn-sm btn-primary text-white hover:btn-primary"
          >
            {t('common.uploadNewPhoto')}
          </button>
          <button
            onClick={onClose}
            className="btn btn-sm btn-secondary hover:bg-gray-300"
          >
            {t('weeklyPlanning.cancel')}
          </button>
        </div>

        <input
          ref={fileInputRef}
          type="file"
          accept="image/*"
          className="sr-only"
          onChange={handleFileChange}
        />
      </div>
    </div>,
    document.body,
  );
}
