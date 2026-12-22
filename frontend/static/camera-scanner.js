/* Progressive camera barcode scanning for staff circulation screens. */
(function () {
  let stream;
  let animation;
  let modal;
  let activeTrigger;

  function closeScanner(focusInput = true) {
    if (animation) cancelAnimationFrame(animation);
    if (stream) stream.getTracks().forEach(track => track.stop());
    stream = null;
    modal?.remove();
    modal = null;
    if (focusInput && activeTrigger) {
      document.querySelector(activeTrigger.dataset.cameraScan)?.focus();
    }
    activeTrigger = null;
  }

  function setStatus(message, tone = '') {
    const status = modal?.querySelector('[data-camera-status]');
    if (!status) return;
    status.textContent = message;
    status.dataset.tone = tone;
  }

  function setScannedValue(target, value) {
    const input = document.querySelector(target);
    if (!input) return;
    input.value = value;
    input.dispatchEvent(new Event('input', { bubbles: true }));
    input.focus();
    const lookup = input.id === 'memberId' ? document.getElementById('memberLookup') :
      input.id === 'accession' ? document.getElementById('copyLookup') :
      document.getElementById('returnMode');
    if (lookup && value.toUpperCase().startsWith('LIB-M-')) lookup.value = 'member_label';
    if (lookup && value.toUpperCase().startsWith('LIB-C-')) lookup.value = 'copy_label';
  }

  function buildModal() {
    const wrapper = document.createElement('div');
    wrapper.className = 'camera-scanner-modal';
    wrapper.dataset.cameraScanner = 'true';
    wrapper.setAttribute('role', 'dialog');
    wrapper.setAttribute('aria-modal', 'true');
    wrapper.setAttribute('aria-labelledby', 'camera-scanner-title');
    wrapper.innerHTML = `
      <div class="camera-scanner-panel">
        <header class="camera-scanner-header">
          <div><span class="camera-scanner-kicker">Circulation tools</span><h2 id="camera-scanner-title">Scan a barcode</h2></div>
          <button type="button" class="camera-scanner-close" data-camera-close aria-label="Close barcode scanner">×</button>
        </header>
        <div class="camera-scanner-frame"><video autoplay playsinline muted></video><span class="camera-scanner-guide" aria-hidden="true"></span></div>
        <p class="camera-scanner-status" data-camera-status>Center the barcode inside the guide.</p>
        <div class="camera-scanner-actions"><button type="button" class="btn btn-outline-secondary" data-camera-manual>Use manual entry</button><button type="button" class="btn btn-primary" data-camera-cancel>Cancel</button></div>
      </div>`;
    wrapper.querySelector('[data-camera-close]').addEventListener('click', () => closeScanner());
    wrapper.querySelector('[data-camera-cancel]').addEventListener('click', () => closeScanner());
    wrapper.querySelector('[data-camera-manual]').addEventListener('click', () => closeScanner());
    wrapper.addEventListener('click', event => {
      if (event.target === wrapper) closeScanner();
    });
    return wrapper;
  }

  async function startScanner(target, trigger) {
    closeScanner(false);
    activeTrigger = trigger;
    modal = buildModal();
    document.body.appendChild(modal);
    modal.querySelector('[data-camera-close]').focus();

    if (!window.isSecureContext || !('BarcodeDetector' in window) || !navigator.mediaDevices?.getUserMedia) {
      setStatus('Camera scanning is unavailable here. Use manual entry or a USB scanner.', 'warning');
      return;
    }

    try {
      stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: { ideal: 'environment' } }, audio: false });
      const video = modal.querySelector('video');
      video.srcObject = stream;
      await video.play();
      const preferred = ['code_128', 'qr_code', 'ean_13', 'ean_8', 'upc_a', 'upc_e'];
      const supported = BarcodeDetector.getSupportedFormats ? await BarcodeDetector.getSupportedFormats() : preferred;
      const formats = preferred.filter(format => supported.includes(format));
      const detector = new BarcodeDetector(formats.length ? { formats } : undefined);
      const detect = async () => {
        if (!modal || !document.body.contains(modal)) return;
        try {
          const results = await detector.detect(video);
          if (results.length && results[0].rawValue) {
            setStatus('Barcode captured.', 'success');
            setScannedValue(target, results[0].rawValue.trim());
            setTimeout(() => closeScanner(), 120);
            return;
          }
        } catch (_) {
          setStatus('Keep the barcode steady inside the guide.', 'warning');
        }
        animation = requestAnimationFrame(detect);
      };
      animation = requestAnimationFrame(detect);
    } catch (error) {
      const message = error?.name === 'NotAllowedError'
        ? 'Camera permission was denied. Use manual entry or enable camera access.'
        : 'Unable to start the camera. Use manual entry or a USB scanner.';
      setStatus(message, 'warning');
    }
  }

  document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && modal) closeScanner();
  });

  document.addEventListener('click', event => {
    const button = event.target.closest('[data-camera-scan]');
    if (button) startScanner(button.dataset.cameraScan, button);
  });
})();
