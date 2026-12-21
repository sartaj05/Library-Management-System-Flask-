/* Progressive barcode scanning for phones with BarcodeDetector support. */
(function () {
  let stream;
  let animation;

  function closeScanner() {
    if (animation) cancelAnimationFrame(animation);
    if (stream) stream.getTracks().forEach(track => track.stop());
    stream = null;
    document.querySelector('[data-camera-scanner]')?.remove();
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

  async function startScanner(target) {
    if (!('BarcodeDetector' in window) || !navigator.mediaDevices?.getUserMedia) {
      alert('Camera barcode scanning is not supported by this browser. Use a USB/keyboard scanner or type the code.');
      return;
    }
    const modal = document.createElement('div');
    modal.dataset.cameraScanner = 'true';
    modal.style.cssText = 'position:fixed;inset:0;z-index:1050;background:#111e;color:#fff;padding:1rem;display:flex;flex-direction:column;gap:.75rem;align-items:center;justify-content:center';
    modal.innerHTML = '<video autoplay playsinline style="width:min(92vw,520px);max-height:65vh;border:3px solid #fff;border-radius:8px"></video><p>Point the camera at a library barcode.</p><button type="button" class="btn btn-light">Cancel</button>';
    modal.querySelector('button').addEventListener('click', closeScanner);
    document.body.appendChild(modal);
    const video = modal.querySelector('video');
    try {
      stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: { ideal: 'environment' } }, audio: false });
      video.srcObject = stream;
      const detector = new BarcodeDetector({ formats: ['code_128', 'qr_code', 'ean_13', 'ean_8'] });
      const detect = async () => {
        if (!document.body.contains(modal)) return;
        try {
          const results = await detector.detect(video);
          if (results.length && results[0].rawValue) {
            setScannedValue(target, results[0].rawValue.trim());
            closeScanner();
            return;
          }
        } catch (_) { /* Camera frames can be unavailable while focusing. */ }
        animation = requestAnimationFrame(detect);
      };
      video.addEventListener('loadeddata', detect, { once: true });
    } catch (error) {
      closeScanner();
      alert('Unable to access the camera. Check browser permission and HTTPS.');
    }
  }

  document.addEventListener('click', event => {
    const button = event.target.closest('[data-camera-scan]');
    if (button) startScanner(button.dataset.cameraScan);
  });
})();

