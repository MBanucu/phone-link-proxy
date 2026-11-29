package org.phonelink.capture;

import java.io.File;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.util.List;

/**
 * The raw-event record without a phone: the row format, the two clocks, the
 * capture join, the coalescing of a repeated event and the drop counter.
 *
 * <p>Plain JDK and the same shape as the proxy suites: a case throws when it
 * fails, the count is the process's status. {@code tests/capture.test.sh} runs
 * it and {@code nix flake check} runs that.
 */
public final class EventLogTest {

    private static int passed;
    private static int failed;

    private EventLogTest() {
    }

    private interface Case {
        void run() throws Exception;
    }

    public static void main(String[] args) throws Exception {
        caseOf("a row carries both clocks and the capture", EventLogTest::oneRow);
        caseOf("identical events are one row with repeat", EventLogTest::repeat);
        caseOf("the join is the causing event, the rest coalesced",
                EventLogTest::coalesced);
        caseOf("a requested capture claims no event", EventLogTest::requested);
        caseOf("pending rows are flushed as coalesced", EventLogTest::flushPending);
        caseOf("captures keep file order", EventLogTest::ordered);
        caseOf("the pending cap drops the oldest and counts them", EventLogTest::capped);
        caseOf("commas and newlines cannot split a row", EventLogTest::escaped);
        System.out.printf("%n%d passed, %d failed%n", passed, failed);
        if (failed > 0) {
            System.exit(1);
        }
    }

    private static void caseOf(String name, Case body) {
        try {
            body.run();
            passed++;
            System.out.println("ok   " + name);
        } catch (Throwable e) {
            failed++;
            System.out.println("FAIL " + name + ": " + e);
        }
    }

    private static void oneRow() throws Exception {
        File file = temp("one");
        try (EventLog log = new EventLog(file)) {
            log.add(1_000, 900, "TYPE_WINDOW_STATE_CHANGED", "com.example",
                    "android.app.Dialog", 0, 3);
            log.capture(7, true);
            check(log.flush(2_000), "the writer drained");
            check(log.dropped() == 0, "nothing was dropped");
        }
        List<String> lines = lines(file);
        same(lines.size(), "line count", 2);
        same(lines.get(0), "header", EventLog.HEADER.trim());
        same(lines.get(1), "row",
                "1000,900,TYPE_WINDOW_STATE_CHANGED,com.example,"
                        + "android.app.Dialog,0,3,1,7");
    }

    private static void repeat() throws Exception {
        File file = temp("repeat");
        try (EventLog log = new EventLog(file)) {
            log.add(10, 100, "TYPE_VIEW_SCROLLED", "com.example", "android.widget.ListView",
                    0, 2);
            log.add(20, 110, "TYPE_VIEW_SCROLLED", "com.example", "android.widget.ListView",
                    0, 2);
            log.add(30, 120, "TYPE_VIEW_SCROLLED", "com.example", "android.widget.ListView",
                    0, 2);
            log.capture(4, true);
            check(log.flush(2_000), "the writer drained");
        }
        List<String> lines = lines(file);
        same(lines.size(), "line count", 2);
        same(lines.get(1), "last receipt, last event time, three repeats",
                "30,120,TYPE_VIEW_SCROLLED,com.example,"
                        + "android.widget.ListView,0,2,3,4");
    }

    private static void coalesced() throws Exception {
        File file = temp("coalesced");
        try (EventLog log = new EventLog(file)) {
            log.add(10, 100, "TYPE_WINDOW_CONTENT_CHANGED", "com.example",
                    "android.widget.FrameLayout", 8, 1);
            log.add(20, 200, "TYPE_WINDOW_STATE_CHANGED", "com.example",
                    "android.app.Dialog", 0, 2);
            log.capture(9, true);
            check(log.flush(2_000), "the writer drained");
        }
        List<String> lines = lines(file);
        check(lines.get(1).endsWith(",8,1,1," + EventLog.COALESCED),
                "the first event was folded in");
        check(lines.get(2).endsWith(",0,2,1,9"), "the last event caused capture 9");
    }

    private static void requested() throws Exception {
        File file = temp("requested");
        try (EventLog log = new EventLog(file)) {
            log.add(10, 100, "TYPE_WINDOW_CONTENT_CHANGED", "com.example",
                    "android.widget.FrameLayout", 0, 1);
            log.capture(3, false);
            check(log.flush(2_000), "the writer drained");
        }
        List<String> lines = lines(file);
        check(lines.get(1).endsWith(",0,1,1," + EventLog.COALESCED),
                "a request does not claim the event that preceded it");
    }

    private static void flushPending() throws Exception {
        File file = temp("flush");
        try (EventLog log = new EventLog(file)) {
            log.add(10, 100, "TYPE_VIEW_FOCUSED", "com.example",
                    "android.widget.EditText", 0, 4);
            log.flushPending();
            check(log.flush(2_000), "the writer drained");
        }
        List<String> lines = lines(file);
        check(lines.get(1).endsWith(",0,4,1," + EventLog.COALESCED),
                "an event with no capture still reaches the file");
    }

    private static void ordered() throws Exception {
        File file = temp("ordered");
        try (EventLog log = new EventLog(file)) {
            log.add(10, 100, "TYPE_VIEW_CLICKED", "com.example",
                    "android.widget.Button", 0, 1);
            log.capture(1, true);
            log.add(20, 200, "TYPE_VIEW_CLICKED", "com.example",
                    "android.widget.Button", 0, 2);
            log.capture(2, true);
            check(log.flush(2_000), "the writer drained");
        }
        List<String> lines = lines(file);
        same(lines.size(), "one header and two rows", 3);
        same(lines.get(0), "header", EventLog.HEADER.trim());
        check(lines.get(1).endsWith(",0,1,1,1"), "capture 1 first");
        check(lines.get(2).endsWith(",0,2,1,2"), "capture 2 second");
    }

    private static void capped() throws Exception {
        File file = temp("capped");
        try (EventLog log = new EventLog(file, 4, 8)) {
            for (int i = 0; i < 10; i++) {
                log.add(100 + i, 200 + i, "TYPE_WINDOW_CONTENT_CHANGED",
                        "com.example", "android.widget.TextView", i, i);
            }
            same(log.dropped() == 6, "the oldest six were dropped", true);
            log.capture(5, true);
            check(log.flush(2_000), "the writer drained");
        }
        List<String> lines = lines(file);
        same(lines.size(), "header and the capped burst", 5);
        check(lines.get(4).endsWith(",9,1,5"), "the newest event caused capture 5");
        check(lines.get(1).endsWith(",6,1," + EventLog.COALESCED),
                "the oldest surviving event is coalesced");
    }

    private static void escaped() throws Exception {
        File file = temp("escaped");
        try (EventLog log = new EventLog(file)) {
            log.add(1, 2, null, "comma,package", "line\nclass", 0, 0);
            log.add(3, 4, "TYPE_VIEW_CLICKED", null, "quote\"class", 0, 0);
            log.capture(1, true);
            check(log.flush(2_000), "the writer drained");
        }
        List<String> lines = lines(file);
        same(lines.get(1), "comma and newline are spaces",
                "1,2,,comma package,line class,0,0,1,coalesced");
        same(lines.get(2), "a null becomes empty and a quote a space",
                "3,4,TYPE_VIEW_CLICKED,,quote class,0,0,1,1");
    }

    private static File temp(String name) throws IOException {
        return new File(Files.createTempDirectory("capture-events-" + name).toFile(),
                "events.csv");
    }

    private static List<String> lines(File file) throws IOException {
        return Files.readAllLines(file.toPath(), StandardCharsets.UTF_8);
    }

    private static void check(boolean value, String what) {
        if (!value) {
            throw new AssertionError(what);
        }
    }

    private static void same(Object value, String what, Object expected) {
        if (expected == null ? value != null : !expected.equals(value)) {
            throw new AssertionError(what + ": expected <" + expected
                    + "> but was <" + value + ">");
        }
    }
}
