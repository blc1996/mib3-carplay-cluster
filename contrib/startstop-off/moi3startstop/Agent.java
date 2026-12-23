/* SPDX-License-Identifier: GPL-3.0-or-later */
package moi3startstop;

import java.io.File;
import java.io.FileOutputStream;
import java.io.OutputStreamWriter;
import java.io.PrintWriter;
import java.lang.instrument.Instrumentation;
import java.lang.reflect.Array;
import java.lang.reflect.Field;
import java.lang.reflect.InvocationHandler;
import java.lang.reflect.Method;
import java.lang.reflect.Proxy;
import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Date;
import java.util.List;
import java.util.Locale;

/**
 * RAM-only Auto Start-Stop default-OFF agent for VW MIB3 LG (MOI3).
 *
 * Uses CarShortcutMenuAPI and CarEcoViewOptionsAPI discovered and verified on
 * 2024 US-spec Golf Mk8 GTI SE (5H0035877D, HW H67, SW 1990).
 *
 * Behavior:
 *   - Turns Start-Stop OFF once per ignition cycle after it becomes available
 *     (existent=true, available=true, restriction=0) and reports ON (true).
 *   - Does not fight the driver if re-enabled manually during the same cycle.
 *   - Re-arms when ecoReady transitions true -> false (ignition off / sleep).
 *   - Honors /data/moi3-modcenter/safemode and USB mib3shim.disable kill-switch.
 *   - Never redefines classes or writes to OEM files.
 */
public final class Agent {
    private static final int MAX_LOG_LINES = 1000;
    private static final long MAX_LOG_BYTES = 128L * 1024L;
    private static final long READY_SETTLE_MS = 1500L;
    private static final long RETRY_INTERVAL_MS = 2500L;
    private static final int MAX_ATTEMPTS_PER_CYCLE = 3;
    private static final long STARTUP_WAIT_MAX_MS = 60000L;
    private static final long TICK_MS = 500L;

    private static final String SHORTCUT_API = "de.vw.mib.asl.clientapi.car.shortcutmenu.CarShortcutMenuAPI";
    private static final String ECO_API = "de.vw.mib.asl.clientapi.car.viewoptions.eco.CarEcoViewOptionsAPI";
    private static final String SAFEMODE_FILE = "/data/moi3-modcenter/safemode";

    private static final List<Object> KEEP_ALIVE = new ArrayList<Object>();
    private static volatile boolean started = false;

    private final Instrumentation inst;
    private final File logFile;
    private final Object logLock = new Object();
    private PrintWriter logWriter;
    private int logLines = 0;
    private long logBytes = 0;
    private boolean logCapped = false;

    private final Object stateLock = new Object();
    private boolean ecoReady = false;
    private long readySinceMs = 0L;
    private boolean ssValid = false;
    private boolean ssActive = false;
    private boolean cycleDone = false;
    private int attemptsThisCycle = 0;
    private long lastSendMs = 0L;
    private boolean killSwitchLogged = false;

    private Object shortcutApi;
    private Class<?> shortcutResponseCls;
    private Object responseProxy;

    private Agent(Instrumentation inst, File dir) {
        this.inst = inst;
        this.logFile = new File(dir, "startstop.log");
    }

    public static void agentmain(String args, Instrumentation inst) {
        if (started) {
            return;
        }
        started = true;
        String dirPath = "/data/moi3-modcenter/agent";
        if (args != null && args.length() > 0) {
            String[] parts = args.split("\\|");
            if (parts.length >= 2 && parts[1].length() > 0) {
                dirPath = parts[1];
            }
        }
        final Agent agent = new Agent(inst, new File(dirPath));
        Thread t = new Thread(new Runnable() {
            public void run() {
                agent.runAgent();
            }
        }, "moi3-ss-off");
        t.setDaemon(true);
        t.setPriority(Thread.MIN_PRIORITY);
        t.start();
    }

    private static long nowMs() {
        return System.nanoTime() / 1000000L;
    }

    private void openLog() {
        try {
            File parent = logFile.getParentFile();
            if (parent != null && !parent.exists()) {
                parent.mkdirs();
            }
            logWriter = new PrintWriter(
                new OutputStreamWriter(new FileOutputStream(logFile, false), "UTF-8"),
                true
            );
        } catch (Throwable ignored) {
            logWriter = null;
        }
    }

    private void log(String msg) {
        synchronized (logLock) {
            if (logWriter == null || logCapped) {
                return;
            }
            String ts = new SimpleDateFormat("HH:mm:ss.SSS", Locale.US).format(new Date());
            String line = ts + " " + msg;
            int estBytes = line.length() + 1;
            if (logLines >= MAX_LOG_LINES || (logBytes + estBytes) > MAX_LOG_BYTES) {
                logWriter.println(ts + " [log cap reached]");
                logWriter.flush();
                logCapped = true;
                return;
            }
            logWriter.println(line);
            logLines++;
            logBytes += estBytes;
        }
    }

    private static String errStr(Throwable t) {
        if (t == null) {
            return "null";
        }
        return t.getClass().getName() + (t.getMessage() != null ? ": " + t.getMessage() : "");
    }

    private boolean isKillSwitchActive() {
        try {
            if (new File(SAFEMODE_FILE).exists()) {
                return true;
            }
            for (int port = 1; port <= 8; port++) {
                if (new File("/tmp/USB/PORT" + port + "/PART1/mib3shim.disable").exists()) {
                    return true;
                }
            }
        } catch (Throwable ignored) {
            // fail open to normal state check
        }
        return false;
    }

    private void runAgent() {
        openLog();
        try {
            log("Start-Stop auto-OFF agent v1 (RAM-only)");
            log("jvm=" + System.getProperty("java.version"));

            Object bundleContext = null;
            Object registry = null;
            Object scApi = null;
            Object ecoApi = null;
            Class<?> scApiCls = null;
            Class<?> ecoApiCls = null;

            long waitStart = nowMs();
            while (nowMs() - waitStart < STARTUP_WAIT_MAX_MS) {
                if (bundleContext == null) {
                    bundleContext = findBundleContext();
                }
                if (bundleContext != null && registry == null) {
                    registry = findAslRegistry(bundleContext);
                }
                if (bundleContext != null && registry != null) {
                    if (scApiCls == null) {
                        scApiCls = findClass(bundleContext, SHORTCUT_API);
                    }
                    if (ecoApiCls == null) {
                        ecoApiCls = findClass(bundleContext, ECO_API);
                    }
                    if (scApiCls != null && scApi == null) {
                        try {
                            scApi = invokeMethod(registry, "getAPI", new Class<?>[] { Class.class, int.class }, scApiCls, Integer.valueOf(0));
                        } catch (Throwable ignored) {
                            scApi = null;
                        }
                    }
                    if (ecoApiCls != null && ecoApi == null) {
                        try {
                            ecoApi = invokeMethod(registry, "getAPI", new Class<?>[] { Class.class, int.class }, ecoApiCls, Integer.valueOf(0));
                        } catch (Throwable ignored) {
                            ecoApi = null;
                        }
                    }
                    if (scApi != null && ecoApi != null) {
                        break;
                    }
                }
                Thread.sleep(1000L);
            }

            if (scApi == null || ecoApi == null) {
                log("init FAILED: scApi=" + (scApi != null) + " ecoApi=" + (ecoApi != null));
                return;
            }

            this.shortcutApi = scApi;
            this.shortcutResponseCls = findClass(bundleContext, SHORTCUT_API + "$Response");
            Class<?> scListenerCls = findClass(bundleContext, SHORTCUT_API + "$Listener");
            Class<?> ecoListenerCls = findClass(bundleContext, ECO_API + "$Listener");

            if (scListenerCls == null || ecoListenerCls == null || shortcutResponseCls == null) {
                log("init FAILED: missing nested interface class scL=" + (scListenerCls != null)
                    + " ecoL=" + (ecoListenerCls != null) + " scResp=" + (shortcutResponseCls != null));
                return;
            }

            this.responseProxy = createResponseProxy(shortcutResponseCls);
            KEEP_ALIVE.add(responseProxy);

            Object scListenerProxy = createShortcutListenerProxy(scListenerCls);
            KEEP_ALIVE.add(scListenerProxy);
            Object scAttrs = invokeMethod(scApi, "attributes", new Class<?>[0]);
            invokeMethod(scAttrs, "subscribe", new Class<?>[] { scListenerCls, int.class }, scListenerProxy, Integer.valueOf(1));
            log("subscribed CarShortcutMenuAPI.Listener");

            Object ecoListenerProxy = createEcoListenerProxy(ecoListenerCls);
            KEEP_ALIVE.add(ecoListenerProxy);
            Object ecoAttrs = invokeMethod(ecoApi, "attributes", new Class<?>[0]);
            invokeMethod(ecoAttrs, "subscribe", new Class<?>[] { ecoListenerCls, int.class }, ecoListenerProxy, Integer.valueOf(1));
            log("subscribed CarEcoViewOptionsAPI.Listener");

            // Read initial cached values
            try {
                Object initValid = invokeMethod(scAttrs, "isStartStopActivationValid", new Class<?>[0]);
                Object initActive = invokeMethod(scAttrs, "getStartStopActivation", new Class<?>[0]);
                boolean v = Boolean.TRUE.equals(initValid);
                boolean a = Boolean.TRUE.equals(initActive);
                log("init shortcut: valid=" + v + " active=" + a);
                onStartStopActivation(v, a);
            } catch (Throwable t) {
                log("init shortcut read error: " + errStr(t));
            }
            try {
                Object initEaValid = invokeMethod(ecoAttrs, "isEAValid", new Class<?>[0]);
                Object initEa = invokeMethod(ecoAttrs, "getEA", new Class<?>[0]);
                boolean v = Boolean.TRUE.equals(initEaValid);
                onEcoEA(v, initEa);
            } catch (Throwable t) {
                log("init eco read error: " + errStr(t));
            }

            log("armed; entering monitor loop");
            while (true) {
                Thread.sleep(TICK_MS);
                tick();
            }
        } catch (Throwable t) {
            log("fatal: " + errStr(t));
        }
    }

    private void onEcoEA(boolean valid, Object eaObj) {
        boolean ready = false;
        boolean isSet = false;
        boolean existent = false;
        boolean available = false;
        int restriction = -1;

        if (valid && eaObj != null) {
            try {
                isSet = Boolean.TRUE.equals(invokeMethod(eaObj, "isStartStopSet", new Class<?>[0]));
                Object fs = invokeMethod(eaObj, "getStartStop", new Class<?>[0]);
                if (fs != null) {
                    existent = Boolean.TRUE.equals(invokeMethod(fs, "getIsExistent", new Class<?>[0]));
                    available = Boolean.TRUE.equals(invokeMethod(fs, "getIsAvailable", new Class<?>[0]));
                    Object rObj = invokeMethod(fs, "getRestriction", new Class<?>[0]);
                    if (rObj instanceof Number) {
                        restriction = ((Number) rObj).intValue();
                    }
                }
                ready = isSet && existent && available && restriction == 0;
            } catch (Throwable t) {
                log("eco parse error: " + errStr(t));
                ready = false;
            }
        }

        synchronized (stateLock) {
            if (ready != ecoReady) {
                boolean prev = ecoReady;
                ecoReady = ready;
                if (ready) {
                    readySinceMs = nowMs();
                    log("ecoReady: false -> true (valid=" + valid + " set=" + isSet
                        + " ex=" + existent + " av=" + available + " restr=" + restriction + ")");
                } else if (prev) {
                    cycleDone = false;
                    attemptsThisCycle = 0;
                    readySinceMs = 0L;
                    lastSendMs = 0L;
                    log("ecoReady: true -> false (re-armed for next ignition cycle; valid="
                        + valid + " set=" + isSet + " ex=" + existent + " av=" + available + " restr=" + restriction + ")");
                }
            }
        }
    }

    private void onStartStopActivation(boolean valid, boolean active) {
        synchronized (stateLock) {
            boolean changed = (valid != ssValid) || (active != ssActive);
            ssValid = valid;
            ssActive = active;
            if (changed) {
                log("startStopActivation: valid=" + valid + " active=" + active
                    + " (ecoReady=" + ecoReady + " attempts=" + attemptsThisCycle + " cycleDone=" + cycleDone + ")");
            }
            if (valid && !active && ecoReady && attemptsThisCycle > 0) {
                if (!cycleDone) {
                    cycleDone = true;
                    log("Start-Stop confirmed OFF after attempt #" + attemptsThisCycle + "; cycle done");
                }
            } else if (valid && active && cycleDone && changed) {
                log("manual ON detected (cycleDone=true); not interfering");
            }
        }
    }

    private void tick() {
        boolean kill = isKillSwitchActive();
        if (kill) {
            if (!killSwitchLogged) {
                killSwitchLogged = true;
                log("kill-switch active (safemode or mib3shim.disable); skipping requests");
            }
            return;
        }
        if (killSwitchLogged) {
            killSwitchLogged = false;
            log("kill-switch cleared");
        }

        int attemptToSend = 0;
        long now = nowMs();
        synchronized (stateLock) {
            if (!ecoReady || !ssValid || !ssActive || cycleDone) {
                return;
            }
            if (readySinceMs <= 0L || (now - readySinceMs) < READY_SETTLE_MS) {
                return;
            }
            if (lastSendMs > 0L && (now - lastSendMs) < RETRY_INTERVAL_MS) {
                return;
            }
            if (attemptsThisCycle >= MAX_ATTEMPTS_PER_CYCLE) {
                cycleDone = true;
                log("max attempts (" + MAX_ATTEMPTS_PER_CYCLE + ") reached this cycle; stopping until next ignition cycle");
                return;
            }
            attemptsThisCycle++;
            lastSendMs = now;
            attemptToSend = attemptsThisCycle;
        }

        try {
            Object reqs = invokeMethod(shortcutApi, "requests", new Class<?>[0]);
            invokeMethod(
                reqs,
                "requestStartStopActivation",
                new Class<?>[] { shortcutResponseCls, boolean.class },
                responseProxy,
                Boolean.FALSE
            );
            log("sent requestStartStopActivation(false) attempt #" + attemptToSend);
        } catch (Throwable t) {
            log("send attempt #" + attemptToSend + " error: " + errStr(t));
        }
    }

    private Object createShortcutListenerProxy(Class<?> iface) {
        return Proxy.newProxyInstance(
            iface.getClassLoader(),
            new Class<?>[] { iface },
            new InvocationHandler() {
                public Object invoke(Object proxy, Method method, Object[] args) throws Throwable {
                    String mn = method.getName();
                    if ("toString".equals(mn)) return "Moi3StartStopListener";
                    if ("hashCode".equals(mn)) return Integer.valueOf(System.identityHashCode(proxy));
                    if ("equals".equals(mn)) return Boolean.valueOf(args != null && args.length == 1 && proxy == args[0]);
                    if ("updateStartStopActivation".equals(mn) && args != null && args.length >= 2) {
                        boolean v = Boolean.TRUE.equals(args[0]);
                        boolean a = Boolean.TRUE.equals(args[1]);
                        onStartStopActivation(v, a);
                    }
                    return defaultReturnValue(method.getReturnType());
                }
            }
        );
    }

    private Object createEcoListenerProxy(Class<?> iface) {
        return Proxy.newProxyInstance(
            iface.getClassLoader(),
            new Class<?>[] { iface },
            new InvocationHandler() {
                public Object invoke(Object proxy, Method method, Object[] args) throws Throwable {
                    String mn = method.getName();
                    if ("toString".equals(mn)) return "Moi3EcoListener";
                    if ("hashCode".equals(mn)) return Integer.valueOf(System.identityHashCode(proxy));
                    if ("equals".equals(mn)) return Boolean.valueOf(args != null && args.length == 1 && proxy == args[0]);
                    if ("updateEA".equals(mn) && args != null && args.length >= 2) {
                        boolean v = Boolean.TRUE.equals(args[0]);
                        onEcoEA(v, args[1]);
                    }
                    return defaultReturnValue(method.getReturnType());
                }
            }
        );
    }

    private Object createResponseProxy(Class<?> iface) {
        return Proxy.newProxyInstance(
            iface.getClassLoader(),
            new Class<?>[] { iface },
            new InvocationHandler() {
                public Object invoke(Object proxy, Method method, Object[] args) throws Throwable {
                    String mn = method.getName();
                    if ("toString".equals(mn)) return "Moi3StartStopResponse";
                    if ("hashCode".equals(mn)) return Integer.valueOf(System.identityHashCode(proxy));
                    if ("equals".equals(mn)) return Boolean.valueOf(args != null && args.length == 1 && proxy == args[0]);
                    StringBuilder sb = new StringBuilder();
                    sb.append("resp ").append(mn).append("(");
                    if (args != null) {
                        for (int i = 0; i < args.length; i++) {
                            if (i > 0) sb.append(", ");
                            sb.append(String.valueOf(args[i]));
                        }
                    }
                    sb.append(")");
                    log(sb.toString());
                    return defaultReturnValue(method.getReturnType());
                }
            }
        );
    }

    private static Object defaultReturnValue(Class<?> ret) {
        if (ret == void.class || !ret.isPrimitive()) return null;
        if (ret == boolean.class) return Boolean.FALSE;
        if (ret == byte.class) return Byte.valueOf((byte) 0);
        if (ret == short.class) return Short.valueOf((short) 0);
        if (ret == char.class) return Character.valueOf('\0');
        if (ret == int.class) return Integer.valueOf(0);
        if (ret == long.class) return Long.valueOf(0L);
        if (ret == float.class) return Float.valueOf(0.0f);
        if (ret == double.class) return Double.valueOf(0.0);
        return null;
    }

    private Method findMethodAccessible(Class<?> cls, String name, Class<?>[] types) {
        if (cls == null) return null;
        try {
            Method m = cls.getMethod(name, types);
            m.setAccessible(true);
            return m;
        } catch (Throwable ignored) {
            // fallback
        }
        for (Class<?> cur = cls; cur != null; cur = cur.getSuperclass()) {
            try {
                Method m = cur.getDeclaredMethod(name, types);
                m.setAccessible(true);
                return m;
            } catch (Throwable ignored) {
                // continue
            }
            Class<?>[] ifaces = cur.getInterfaces();
            for (int i = 0; i < ifaces.length; i++) {
                Method m = findMethodAccessible(ifaces[i], name, types);
                if (m != null) return m;
            }
        }
        return null;
    }

    private Object invokeMethod(Object target, String name, Class<?>[] types, Object... args) throws Exception {
        if (target == null) {
            throw new IllegalArgumentException("target is null for " + name);
        }
        Method m = findMethodAccessible(target.getClass(), name, types);
        if (m == null) {
            throw new NoSuchMethodException(target.getClass().getName() + "." + name);
        }
        return m.invoke(target, args);
    }

    private Class<?> findLoadedClass(String name) {
        Class<?>[] classes = inst.getAllLoadedClasses();
        if (classes == null) return null;
        for (int i = 0; i < classes.length; i++) {
            Class<?> c = classes[i];
            if (c != null && name.equals(c.getName())) return c;
        }
        return null;
    }

    private Class<?> findClass(Object bundleContext, String name) {
        Class<?> loaded = findLoadedClass(name);
        if (loaded != null) return loaded;
        if (bundleContext == null) return null;
        try {
            Object bundlesObj = invokeMethod(bundleContext, "getBundles", new Class<?>[0]);
            if (bundlesObj != null && bundlesObj.getClass().isArray()) {
                int len = Array.getLength(bundlesObj);
                for (int i = 0; i < len; i++) {
                    Object b = Array.get(bundlesObj, i);
                    if (b == null) continue;
                    try {
                        Object clsObj = invokeMethod(b, "loadClass", new Class<?>[] { String.class }, name);
                        if (clsObj instanceof Class<?>) return (Class<?>) clsObj;
                    } catch (Throwable ignored) {
                        // next bundle
                    }
                }
            }
        } catch (Throwable ignored) {
            // ignore
        }
        return null;
    }

    private Object findBundleContext() {
        try {
            Class<?> sm = findLoadedClass("de.vw.mib.asl.framework.internal.framework.ServiceManager");
            if (sm != null) {
                Field f = sm.getDeclaredField("bundleContext");
                f.setAccessible(true);
                Object ctx = f.get(null);
                if (ctx != null) return ctx;
            }
        } catch (Throwable ignored) {
            // ignore
        }
        return null;
    }

    private Object findAslRegistry(Object bundleContext) {
        try {
            Object ref = invokeMethod(bundleContext, "getServiceReference", new Class<?>[] { String.class }, "de.vw.mib.asl.clientapi.ASLClientAPIRegistry");
            if (ref == null) return null;
            Method[] methods = bundleContext.getClass().getMethods();
            for (int i = 0; i < methods.length; i++) {
                Method m = methods[i];
                if (!"getService".equals(m.getName())) continue;
                Class<?>[] params = m.getParameterTypes();
                if (params.length == 1 && params[0].isAssignableFrom(ref.getClass())) {
                    m.setAccessible(true);
                    return m.invoke(bundleContext, ref);
                }
            }
        } catch (Throwable ignored) {
            // ignore
        }
        return null;
    }
}
