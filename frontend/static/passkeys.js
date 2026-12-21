function passkeyBytes(value) {
  const padded = value.replace(/-/g, '+').replace(/_/g, '/') + '==='.slice((value.length + 3) % 4);
  const binary = atob(padded);
  return Uint8Array.from(binary, (character) => character.charCodeAt(0));
}

function passkeyBase64(value) {
  const bytes = new Uint8Array(value);
  let binary = '';
  bytes.forEach((byte) => { binary += String.fromCharCode(byte); });
  return btoa(binary).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

function passkeyCreationOptions(options) {
  options.challenge = passkeyBytes(options.challenge);
  options.user.id = passkeyBytes(options.user.id);
  (options.excludeCredentials || []).forEach((credential) => { credential.id = passkeyBytes(credential.id); });
  return options;
}

function passkeyCredentialPayload(credential, registration) {
  const response = credential.response;
  const payload = {
    id: credential.id, rawId: passkeyBase64(credential.rawId), type: credential.type,
    response: { clientDataJSON: passkeyBase64(response.clientDataJSON) },
  };
  if (registration) {
    payload.response.attestationObject = passkeyBase64(response.attestationObject);
    payload.response.transports = response.getTransports ? response.getTransports() : [];
  } else {
    payload.response.authenticatorData = passkeyBase64(response.authenticatorData);
    payload.response.signature = passkeyBase64(response.signature);
    payload.response.userHandle = response.userHandle ? passkeyBase64(response.userHandle) : null;
  }
  return payload;
}

async function registerPasskey() {
  const status = document.getElementById('passkey-status');
  try {
    if (!window.PublicKeyCredential) throw new Error('This browser does not support passkeys.');
    const optionsResponse = await fetch('/staff/passkeys/options');
    const options = passkeyCreationOptions(await optionsResponse.json());
    if (!optionsResponse.ok) throw new Error(options.error || 'Could not start registration.');
    const credential = await navigator.credentials.create({ publicKey: options });
    const csrf = document.querySelector('meta[name="csrf-token"]')?.content || '';
    const response = await fetch('/staff/passkeys/register', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf }, body: JSON.stringify(passkeyCredentialPayload(credential, true)) });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || 'Registration failed.');
    status.textContent = result.message;
    window.location.reload();
  } catch (error) { status.textContent = error.message; }
}

document.getElementById('register-passkey')?.addEventListener('click', registerPasskey);
