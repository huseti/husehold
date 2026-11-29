import { useEffect, useRef, useState } from 'react';

// Same breakpoint as the bottom-sheet styling of .modal-panel in index.css --
// above it dialogs are centered and there is nothing to swipe away.
const PHONE_QUERY = '(max-width: 639px)';
const DISMISS_PX = 100; // drag at least this far down to close on release...
const FLICK_PX_PER_MS = 0.5; // ...or flick down at least this fast
const FLICK_MIN_PX = 24;
const ANIMATION_MS = 200;

// Pull-down-to-close for a dialog shown as a bottom sheet on phones. Returns
// a ref for the .modal-panel element: <div ref={useSheetDismiss(onClose)} ...>.
//
// Only takes over when the sheet's content is scrolled to the very top and the
// finger moves down -- otherwise the touch is a normal scroll (pulling down on
// a scrolled recipe scrolls it back up first, like native iOS sheets). The
// sheet follows the finger and on release either slides out and calls
// onClose, or snaps back. Range sliders and anything marked
// data-no-sheet-dismiss are left alone.
//
// Listeners are attached by hand (not React's onTouchMove) because stopping
// the browser's own scroll/bounce needs a non-passive touchmove listener.
export function useSheetDismiss(onClose) {
  const [panel, setPanel] = useState(null);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  useEffect(() => {
    if (!panel) return undefined;
    let gesture = null; // { startX, startY, lastY, lastT, velocity, claimed, offset }
    let closing = false;

    const scrolledAboveTop = (target) => {
      for (let el = target; el; el = el.parentElement) {
        if (el.scrollTop > 0) return true;
        if (el === panel) return false;
      }
      return false;
    };

    const animateTo = (transform, after) => {
      panel.style.transition = `transform ${ANIMATION_MS}ms ease-out`;
      panel.style.transform = transform;
      window.setTimeout(() => {
        panel.style.transition = '';
        after?.();
      }, ANIMATION_MS);
    };

    const onTouchStart = (e) => {
      gesture = null;
      if (closing || e.touches.length !== 1 || !window.matchMedia(PHONE_QUERY).matches) return;
      if (e.target.closest('input[type="range"], [data-no-sheet-dismiss]')) return;
      if (scrolledAboveTop(e.target)) return;
      const { clientX, clientY } = e.touches[0];
      gesture = {
        startX: clientX, startY: clientY, lastY: clientY, lastT: performance.now(), velocity: 0, claimed: false, offset: 0,
      };
    };

    const onTouchMove = (e) => {
      if (!gesture) return;
      const { clientX, clientY } = e.touches[0];
      const dx = clientX - gesture.startX;
      const dy = clientY - gesture.startY;
      if (!gesture.claimed) {
        if (dx === 0 && dy === 0) return;
        // Decided on the very first movement: once the browser has started a
        // native scroll, later touchmoves can no longer be cancelled.
        if (dy <= 0 || Math.abs(dx) > dy) {
          gesture = null;
          return;
        }
        gesture.claimed = true;
        panel.style.transition = 'none';
      }
      e.preventDefault();
      const now = performance.now();
      const dt = now - gesture.lastT;
      if (dt > 0) gesture.velocity = (clientY - gesture.lastY) / dt;
      gesture.lastY = clientY;
      gesture.lastT = now;
      gesture.offset = Math.max(0, dy);
      panel.style.transform = `translateY(${gesture.offset}px)`;
    };

    const onTouchEnd = () => {
      if (!gesture?.claimed) {
        gesture = null;
        return;
      }
      const { offset, velocity } = gesture;
      gesture = null;
      if (offset > DISMISS_PX || (velocity > FLICK_PX_PER_MS && offset > FLICK_MIN_PX)) {
        closing = true;
        animateTo('translateY(100%)', () => {
          onCloseRef.current?.();
          // Still mounted a moment later (onClose kept the dialog open, e.g.
          // a cancelled "discard changes?")? Bring the sheet back.
          window.setTimeout(() => {
            if (!panel.isConnected) return;
            closing = false;
            animateTo('', null);
          }, 50);
        });
      } else {
        animateTo('', null);
      }
    };

    panel.addEventListener('touchstart', onTouchStart, { passive: true });
    panel.addEventListener('touchmove', onTouchMove, { passive: false });
    panel.addEventListener('touchend', onTouchEnd);
    panel.addEventListener('touchcancel', onTouchEnd);
    return () => {
      panel.removeEventListener('touchstart', onTouchStart);
      panel.removeEventListener('touchmove', onTouchMove);
      panel.removeEventListener('touchend', onTouchEnd);
      panel.removeEventListener('touchcancel', onTouchEnd);
    };
  }, [panel]);

  return setPanel;
}
