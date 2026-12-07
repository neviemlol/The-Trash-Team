// Sign-in and registration pages. The server repeats every check below;
// these only give feedback before submitting.

const $ = selector => document.querySelector(selector);

// Keep in sync with PASSWORD_RULES in auth.py.
export const PASSWORD_RULES = [
  { key: 'length', label: 'At least 10 characters', test: p => [...p].length >= 10 },
  { key: 'upper', label: 'At least one uppercase letter', test: p => /\p{Uppercase}/u.test(p) },
  { key: 'digits', label: 'At least two digits (0–9)', test: p => (p.match(/[0-9]/g) || []).length >= 2 },
  { key: 'special', label: 'At least one special character, such as !, @, or #', test: p => /[^\p{L}\p{N}\s]/u.test(p) }
];

async function postJson(path, body, { credentials = 'same-origin' } = {}) {
  const response = await fetch(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
    credentials,
    signal: AbortSignal.timeout(15000)
  });
  let data = {};
  try { data = await response.json(); } catch { /* handled below */ }
  return { ok: response.ok, status: response.status, data };
}

const networkMessage = 'Could not reach the server. Check your connection and try again.';
const REGISTER_URL = 'http://10.61.1.89:5000/api/register';
// ---------------------------------------------------------------- sign in

function initLogin(form) {
  const params = new URLSearchParams(window.location.search);
  if (params.get('registered') === '1') {
    $('#notice').textContent = 'Account created. You can now sign in.';
    $('#notice').hidden = false;
    history.replaceState(null, '', '/login');
  }
  form.addEventListener('submit', async event => {
    event.preventDefault();
    const button = form.querySelector('button[type=submit]');
    const error = $('#form-error');
    error.textContent = '';
    const email = $('#email').value.trim();
    const password = $('#password').value;
    if (!email || !password) {
      error.textContent = 'Enter your email and password.';
      (email ? $('#password') : $('#email')).focus();
      return;
    }
    button.disabled = true;
    try {
      const { ok, data } = await postJson('/api/auth/login', { email, password });
      if (ok) {
        window.location.replace(data.redirect || '/');
        return;
      }
      error.textContent = data.error || 'Sign-in failed. Try again.';
      $('#password').value = '';
      $('#password').focus();
    } catch {
      error.textContent = networkMessage;
    } finally {
      button.disabled = false;
    }
  });
}

// ---------------------------------------------------------------- register

function renderRules(password, highlightMissing = false) {
  const missing = [];
  for (const rule of PASSWORD_RULES) {
    const item = document.querySelector(`#password-rules [data-rule="${rule.key}"]`);
    const met = rule.test(password);
    if (!met) missing.push(rule);
    item.classList.toggle('met', met);
    item.classList.toggle('missing', !met && highlightMissing);
    item.querySelector('.rule-state').textContent = met ? ' (met)' : ' (not met)';
  }
  return missing;
}

function setFieldError(name, message, invalid = Boolean(message)) {
  const input = document.getElementById(name);
  const target = document.getElementById(`${name}-error`);
  if (target) target.textContent = message || '';
  if (input) {
    if (invalid) input.setAttribute('aria-invalid', 'true');
    else input.removeAttribute('aria-invalid');
  }
}

function initRegister(form) {
  const type = window.location.pathname.endsWith('/collector') ? 'collector' : 'citizen';
  const fields = ['firstName', 'lastName', 'email', 'password', ...(type === 'collector' ? ['adminKey'] : [])];
  const label = type === 'collector' ? 'collector' : 'citizen';
  document.title = `Create a ${label} account · Binwise`;
  $('#register-title').textContent = `Create a ${label} account`;
  $('#register-submit').textContent = `Create ${label} account`;
  if (type === 'collector') {
    $('#admin-key-group').hidden = false;
    $('#adminKey').required = true;
    $('#register-intro').textContent = 'All fields are required. Collector accounts need the admin key from your administrator.';
  } else {
    $('#admin-key-group').remove();
  }

  const password = $('#password');
  renderRules('');
  password.addEventListener('input', () => {
    const missing = renderRules(password.value, $('#password-error').textContent !== '');
    if ($('#password-error').textContent) {
      setFieldError('password', missing.length ? passwordMessage(missing.map(rule => rule.label)) : '');
    }
  });
  for (const name of fields.filter(name => name !== 'password')) {
    document.getElementById(name).addEventListener('input', () => setFieldError(name, ''));
  }

  form.addEventListener('submit', async event => {
    event.preventDefault();
    const button = $('#register-submit');
    $('#form-error').textContent = '';
    const values = Object.fromEntries(fields.map(name => [name, document.getElementById(name).value]));

    // Client-side checks (the server enforces the same rules).
    const errors = {};
    if (!values.firstName.trim()) errors.firstName = 'First name is required.';
    if (!values.lastName.trim()) errors.lastName = 'Last name is required.';
    if (!values.email.trim()) errors.email = 'Email is required.';
    else if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(values.email.trim())) errors.email = 'Enter a valid email address.';
    const missing = renderRules(values.password, true);
    if (!values.password) errors.password = 'Password is required.';
    else if (missing.length) errors.password = passwordMessage(missing.map(rule => rule.label));
    if (type === 'collector' && !values.adminKey) errors.adminKey = 'Admin key is required.';
    for (const name of fields) setFieldError(name, errors[name]);
    if (Object.keys(errors).length) {
      $('#form-error').textContent = 'Please correct the highlighted fields.';
      document.getElementById(fields.find(name => errors[name])).focus();
      return;
    }

    button.disabled = true;
    try {
      const { ok, status, data } = await postJson('/api/auth/register', { accountType: type, ...values }, {credentials: 'omit'});
      if (ok) {
        window.location.assign(data.redirect || '/login?registered=1');
        return;
      }
      const fieldErrors = data.fieldErrors || {};
      // A field message identical to the form-level message is shown once.
      for (const name of fields) {
        const message = fieldErrors[name];
        setFieldError(name, message === data.error ? '' : message, Boolean(message));
      }
      if (Array.isArray(data.passwordMissing) && data.passwordMissing.length) {
        renderRules(values.password, true);
      }
      $('#form-error').textContent = data.error || 'Registration failed. Try again.';
      if (type === 'collector' && (status === 403 || status === 423)) {
        $('#adminKey').value = '';
        $('#adminKey').focus();
      } else {
        const first = fields.find(name => fieldErrors[name]);
        if (first) document.getElementById(first).focus();
      }
    } catch {
      $('#form-error').textContent = networkMessage;
    } finally {
      button.disabled = false;
    }
  });
}

function passwordMessage(labels) {
  return `Password is missing: ${labels.join('; ')}.`;
}

const loginForm = $('#login-form');
if (loginForm) initLogin(loginForm);
const registerForm = $('#register-form');
if (registerForm) initRegister(registerForm);
