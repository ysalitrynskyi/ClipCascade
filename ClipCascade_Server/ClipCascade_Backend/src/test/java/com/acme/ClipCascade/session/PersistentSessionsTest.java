package com.acme.ClipCascade.session;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.util.List;

import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.test.web.server.LocalServerPort;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.web.socket.CloseStatus;

import com.acme.ClipCascade.support.LoginClient;
import com.acme.clipcascade.ClipCascadeApplication;

/**
 * Sessions kept in the database (CC_SESSION_PERSISTENCE_ENABLED=true): their
 * lifetime before and after login, removal of expired rows, and how open
 * WebSockets follow them.
 *
 * The idle timeout is three seconds, sockets are checked every 300 ms and
 * expired rows are removed every second, so that each can be observed.
 */
@SpringBootTest(
        webEnvironment = SpringBootTest.WebEnvironment.RANDOM_PORT,
        classes = ClipCascadeApplication.class,
        properties = {
                "CC_INITIAL_ADMIN_PASSWORD=" + LoginClient.ADMIN_PASSWORD,
                "CC_SERVER_DB_URL=jdbc:h2:mem:sessions_persistent;MODE=PostgreSQL;DB_CLOSE_DELAY=-1",
                "spring.datasource.password=",
                "CC_SESSION_PERSISTENCE_ENABLED=true",
                "CC_SESSION_TIMEOUT=3s",
                "CC_ANONYMOUS_SESSION_TIMEOUT=2s",
                "app.session.cleanup-cron=* * * * * *",
                "app.websocket.session-check-interval-ms=300",
                "logging.file.name=${java.io.tmpdir}/clipcascade-test.log"
        })
class PersistentSessionsTest {

    private static final String SOCKET = "/clipsocket";

    @LocalServerPort
    private int port;

    @Autowired
    private JdbcTemplate jdbc;

    private List<Integer> timeoutOf(String sessionId) {
        return jdbc.queryForList(
                "SELECT MAX_INACTIVE_INTERVAL FROM SPRING_SESSION WHERE SESSION_ID = ?", Integer.class, sessionId);
    }

    private boolean stored(String sessionId) {
        return !timeoutOf(sessionId).isEmpty();
    }

    private static void awaitTrue(java.util.function.BooleanSupplier condition, long millis, String message)
            throws InterruptedException {
        long deadline = System.currentTimeMillis() + millis;
        while (!condition.getAsBoolean()) {
            if (System.currentTimeMillis() > deadline) {
                throw new AssertionError(message);
            }
            Thread.sleep(100);
        }
    }

    @Test
    void sessionStartsShortAndGetsTheConfiguredTimeoutAtLogin() throws Exception {
        LoginClient client = new LoginClient(port);

        client.openLoginPage();
        String anonymousId = client.sessionId();
        assertEquals(List.of(2), timeoutOf(anonymousId));

        client.login();
        assertNotEquals(anonymousId, client.sessionId());
        assertEquals(List.of(3), timeoutOf(client.sessionId()));
        assertFalse(stored(anonymousId));
    }

    @Test
    void expiredRowsAreRemovedOnTheCleanupSchedule() throws Exception {
        LoginClient anonymous = new LoginClient(port);
        anonymous.openLoginPage();
        LoginClient loggedIn = new LoginClient(port);
        loggedIn.login();
        LoginClient.Socket socket = loggedIn.openSocket(SOCKET);
        assertTrue(stored(anonymous.sessionId()));

        // Nothing reads the anonymous session again; only the cleanup can remove it.
        awaitTrue(() -> !stored(anonymous.sessionId()), 6000,
                "the expired session row was never removed");

        // A session that is still alive is left alone.
        assertTrue(stored(loggedIn.sessionId()));
        socket.session().close();
    }

    @Test
    void openSocketKeepsItsLoginFromIdlingOut() throws Exception {
        LoginClient client = new LoginClient(port);
        client.login();
        LoginClient.Socket socket = client.openSocket(SOCKET);

        // More than twice the idle timeout, with no HTTP request in between.
        Thread.sleep(7000);

        assertTrue(socket.isOpen(), "a connected client was dropped for being idle");
        assertTrue(stored(client.sessionId()));
        assertTrue(client.isLoggedIn(), "the login expired under an open socket");
        socket.session().close();
    }

    @Test
    void idleTimeoutRunsAgainOnceTheSocketIsClosed() throws Exception {
        LoginClient client = new LoginClient(port);
        client.login();
        LoginClient.Socket socket = client.openSocket(SOCKET);
        Thread.sleep(4000);
        assertTrue(socket.isOpen());

        socket.session().close();
        Thread.sleep(4500);

        assertFalse(client.isLoggedIn(), "the login outlived its idle timeout with no socket open");
    }

    @Test
    void socketIsClosedWhenItsLoginEnds() throws Exception {
        LoginClient client = new LoginClient(port);
        client.login();
        LoginClient.Socket socket = client.openSocket(SOCKET);
        Thread.sleep(600);
        assertTrue(socket.isOpen());

        // The session ends without any of the explicit logout or revoke paths.
        jdbc.update("DELETE FROM SPRING_SESSION WHERE SESSION_ID = ?", client.sessionId());

        CloseStatus status = socket.awaitClose(5);
        assertEquals(1008, status.getCode());
    }

    @Test
    void keepAliveDoesNotChangeTheSessionsTimeoutOrIdentity() throws Exception {
        LoginClient client = new LoginClient(port);
        client.login();
        LoginClient.Socket socket = client.openSocket(SOCKET);
        long firstExpiry = jdbc.queryForObject(
                "SELECT EXPIRY_TIME FROM SPRING_SESSION WHERE SESSION_ID = ?", Long.class, client.sessionId());

        Thread.sleep(2500);

        var row = jdbc.queryForMap("SELECT MAX_INACTIVE_INTERVAL, EXPIRY_TIME, LAST_ACCESS_TIME, PRINCIPAL_NAME"
                + " FROM SPRING_SESSION WHERE SESSION_ID = ?", client.sessionId());
        assertEquals(3, ((Number) row.get("MAX_INACTIVE_INTERVAL")).intValue());
        assertEquals(LoginClient.ADMIN, row.get("PRINCIPAL_NAME"));
        long expiry = ((Number) row.get("EXPIRY_TIME")).longValue();
        assertTrue(expiry > firstExpiry, "the idle timeout was not restarted");
        assertEquals(((Number) row.get("LAST_ACCESS_TIME")).longValue() + 3000, expiry);
        socket.session().close();
    }

    @Test
    void loggingInAgainOnTheSameSessionKeepsItsSocket() throws Exception {
        LoginClient client = new LoginClient(port);
        client.login();
        String firstId = client.sessionId();
        LoginClient.Socket socket = client.openSocket(SOCKET);

        client.login();
        assertNotEquals(firstId, client.sessionId());
        Thread.sleep(1500);
        assertTrue(socket.isOpen(), "the socket was closed although its login continued");

        client.logout();
        assertEquals(1008, socket.awaitClose(5).getCode());
    }
}
