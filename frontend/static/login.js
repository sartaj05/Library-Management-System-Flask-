async function handleLogin(event) {
  event.preventDefault();
  const form = event.currentTarget;
  window.LibraryLoading?.start(form);
  const email = document.getElementById('email').value;
  const password = document.getElementById('password').value;

  // Create a JSON payload
  const payload = { email, password };

  try {
    // Send the form data as JSON via POST request
    let response = await staffFetch('/loginuser', {
        method: 'POST',
        headers: {
            'Content-Type': 'application/json'
        },
        body: JSON.stringify(payload)
    });

    // Parse the response as JSON
    const result = await response.json();

    // Check if the response is not OK
    if (!response.ok) {
        throw new Error(result.message || 'An unknown error occurred');
    }

    // Success: Show success message and redirect if needed
    window.LibraryValidation?.summary(form, result.message || 'Login successful.');
    document.getElementById("loginForm").reset(); // Clear the form fields
    // Redirect to the main page or dashboard after successful login
    window.location.href = "/index";
  } catch (error) {
    console.error(error);
    window.LibraryValidation?.summary(form, error.message || 'Failed to log in');
  } finally {
    window.LibraryLoading?.stop(form);
  }
}
