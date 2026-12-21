function loginPasskeyBytes(value) {
  const padded = value.replace(/-/g, '+').replace(/_/g, '/') + '==='.slice((value.length + 3) % 4);
  const binary = atob(padded);
  return Uint8Array.from(binary, (character) => character.charCodeAt(0));
}

function loginPasskeyBase64(value) {
  const bytes = new Uint8Array(value);
  let binary = '';
  bytes.forEach((byte) => { binary += String.fromCharCode(byte); });
  return btoa(binary).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

document.getElementById('passkey-login')?.addEventListener('click', async () => {
  const status = document.getElementById('passkey-login-status');
  try {
    if (!window.PublicKeyCredential) throw new Error('This browser does not support passkeys.');
    const optionsResponse = await fetch('/passkey/options', { method: 'POST' });
    const options = await optionsResponse.json();
    if (!optionsResponse.ok) throw new Error(options.error || 'Could not start passkey sign-in.');
    options.challenge = loginPasskeyBytes(options.challenge);
    (options.allowCredentials || []).forEach((credential) => { credential.id = loginPasskeyBytes(credential.id); });
    const credential = await navigator.credentials.get({ publicKey: options });
    const response = credential.response;
    const result = await fetch('/passkey/verify', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ id: credential.id, rawId: loginPasskeyBase64(credential.rawId), type: credential.type, response: { clientDataJSON: loginPasskeyBase64(response.clientDataJSON), authenticatorData: loginPasskeyBase64(response.authenticatorData), signature: loginPasskeyBase64(response.signature), userHandle: response.userHandle ? loginPasskeyBase64(response.userHandle) : null } }) });
    const payload = await result.json();
    if (!result.ok) throw new Error(payload.error || 'Passkey sign-in failed.');
    window.location.assign('/index');
  } catch (error) { status.textContent = error.message; }
});
