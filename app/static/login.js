/* Login / Register — clean auth flow */

const tabLogin = document.getElementById("tabLogin");
const tabRegister = document.getElementById("tabRegister");
const authTitle = document.getElementById("authTitle");
const authSubtitle = document.getElementById("authSubtitle");
const nameField = document.getElementById("nameField");
const nameInput = document.getElementById("nameInput");
const emailInput = document.getElementById("emailInput");
const passwordInput = document.getElementById("passwordInput");
const authError = document.getElementById("authError");
const authSubmit = document.getElementById("authSubmit");
const switchText = document.getElementById("switchText");
const switchButton = document.getElementById("switchButton");
const authForm = document.getElementById("authForm");

let mode = "login";

function setMode(next) {
    mode = next;
    const isLogin = mode === "login";

    tabLogin.classList.toggle("active", isLogin);
    tabRegister.classList.toggle("active", !isLogin);
    nameField.classList.toggle("hidden", isLogin);

    authTitle.textContent = isLogin ? "Welcome back" : "Create your account";
    authSubtitle.textContent = isLogin
        ? "Sign in to view your saved business reports."
        : "Sign up to save and manage your research reports.";
    authSubmit.textContent = isLogin ? "Sign in" : "Create account";
    passwordInput.autocomplete = isLogin ? "current-password" : "new-password";

    switchText.textContent = isLogin ? "Don't have an account?" : "Already have an account?";
    switchButton.textContent = isLogin ? "Create one" : "Sign in";

    authError.classList.add("hidden");
}

async function post(url, body) {
    const response = await fetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
        const detail = Array.isArray(data.detail)
            ? data.detail.map(item => item.msg).join(", ")
            : data.detail;
        throw new Error(detail || "Something went wrong. Please try again.");
    }
    return data;
}

tabLogin.addEventListener("click", () => setMode("login"));
tabRegister.addEventListener("click", () => setMode("register"));
switchButton.addEventListener("click", () => setMode(mode === "login" ? "register" : "login"));

authForm.addEventListener("submit", async event => {
    event.preventDefault();
    authError.classList.add("hidden");

    const email = emailInput.value.trim();
    const password = passwordInput.value;
    const name = nameInput.value.trim();

    if (mode === "register" && name.length < 2) {
        return showError("Please enter your name.");
    }
    if (!email || !password) {
        return showError("Please fill in your email and password.");
    }
    if (mode === "register" && password.length < 6) {
        return showError("Password must be at least 6 characters.");
    }

    authSubmit.disabled = true;
    authSubmit.textContent = mode === "login" ? "Signing in…" : "Creating account…";

    try {
        const url = mode === "login" ? "/api/auth/login" : "/api/auth/register";
        const payload = mode === "login" ? { email, password } : { name, email, password };
        await post(url, payload);
        window.location.href = "/";
    } catch (error) {
        showError(error.message);
    } finally {
        authSubmit.disabled = false;
        authSubmit.textContent = mode === "login" ? "Sign in" : "Create account";
    }
});

function showError(message) {
    authError.textContent = message;
    authError.classList.remove("hidden");
}

// Already signed in → go straight to the dashboard.
fetch("/api/auth/me")
    .then(response => { if (response.ok) window.location.href = "/"; })
    .catch(() => {});

setMode("login");
