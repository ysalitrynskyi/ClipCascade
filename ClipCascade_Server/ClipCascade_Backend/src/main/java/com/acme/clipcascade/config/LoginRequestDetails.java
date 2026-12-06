package com.acme.clipcascade.config;

import java.io.Serial;

import jakarta.servlet.http.HttpServletRequest;

import org.springframework.security.core.CredentialsContainer;
import org.springframework.security.web.authentication.WebAuthenticationDetails;

/**
 * The extra field of a sign-in request: the format 1 value a client sends
 * once, when the server asks for it, to move its account to format 2.
 *
 * Authentication details are kept in the session after login, so the value is
 * transient and erased as soon as authentication has finished.
 */
public class LoginRequestDetails extends WebAuthenticationDetails implements CredentialsContainer {

    @Serial
    private static final long serialVersionUID = 1L;

    public static final String LEGACY_PASSWORD_PARAMETER = "legacy_password";

    private transient String legacyPassword;

    public LoginRequestDetails(HttpServletRequest request) {
        super(request);
        this.legacyPassword = request.getParameter(LEGACY_PASSWORD_PARAMETER);
    }

    public String getLegacyPassword() {
        return legacyPassword;
    }

    @Override
    public void eraseCredentials() {
        legacyPassword = null;
    }
}
