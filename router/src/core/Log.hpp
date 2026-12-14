/*
 * (c) Copyright, Real-Time Innovations, 2026.  All rights reserved.
 * RTI grants Licensee a license to use, modify, compile, and create derivative
 * works of the software solely for use with RTI Connext DDS. Licensee may
 * redistribute copies of the software provided that all such copies are subject
 * to this license. The software is provided "as is", with no warranty of any
 * type, including any warranty for fitness for any purpose. RTI is under no
 * obligation to maintain or support the software. RTI shall not be liable for
 * any incidental or consequential damages arising out of the use or inability
 * to use the software.
 */

/**
 * @file Log.hpp
 * @brief Thread-safe structured `logfmt` logger for the gateway processor plugin.
 *
 * Emits one `key=value` line per event to `stderr`, tagged `source=router`.
 * Values containing spaces, `'='`, tabs, or quotes are quoted and escaped.
 */

#pragma once

#include <chrono>
#include <ctime>
#include <initializer_list>
#include <iostream>
#include <mutex>
#include <sstream>
#include <string>
#include <utility>

namespace router {

/// Severity level stamped into `level=<LEVEL>`.
enum class LogLevel { Debug, Info, Warn, Error };

/// Convert `LogLevel` to its uppercase wire label (`DEBUG`, `INFO`, `WARN`, `ERROR`).
inline const char *to_string(LogLevel l) {
    switch (l) {
    case LogLevel::Debug: return "DEBUG";
    case LogLevel::Info:  return "INFO";
    case LogLevel::Warn:  return "WARN";
    case LogLevel::Error: return "ERROR";
    }
    return "INFO";
}

namespace detail {

/// Process-wide mutex serializing `stderr` writes across Routing Service threads.
inline std::mutex &log_mutex() {
    static std::mutex m;
    return m;
}

/// Quote and escape `v` if it is empty or contains whitespace, `'='`, or `'"'`.
inline std::string quote_if_needed(const std::string &v) {
    bool needs = v.empty();
    for (char c : v) {
        if (c == ' ' || c == '=' || c == '"' || c == '\t') {
            needs = true;
            break;
        }
    }
    if (!needs) {
        return v;
    }
    std::string out;
    out.reserve(v.size() + 2);
    out.push_back('"');
    for (char c : v) {
        if (c == '"' || c == '\\') {
            out.push_back('\\');
        }
        out.push_back(c);
    }
    out.push_back('"');
    return out;
}

/// Format current UTC wall-clock time as ISO-8601 `YYYY-MM-DDTHH:MM:SS.mmmZ`.
inline std::string timestamp() {
    using namespace std::chrono;
    auto now = system_clock::now();
    auto t = system_clock::to_time_t(now);
    auto ms = duration_cast<milliseconds>(now.time_since_epoch()).count() % 1000;
    std::tm tm{};
    gmtime_r(&t, &tm);
    char buf[32];
    std::strftime(buf, sizeof(buf), "%Y-%m-%dT%H:%M:%S", &tm);
    std::ostringstream os;
    os << buf << '.';
    os.width(3);
    os.fill('0');
    os << ms << 'Z';
    return os.str();
}

} // namespace detail

using LogFields = std::initializer_list<std::pair<std::string, std::string>>;

/// Emit one structured `logfmt` record to `stderr` under `detail::log_mutex()`.
inline void log(LogLevel level, const std::string &event, LogFields fields = {}) {
    std::ostringstream os;
    os << "ts=" << detail::timestamp()
       << " level=" << to_string(level)
       << " source=router"
       << " event=" << detail::quote_if_needed(event);
    for (const auto &kv : fields) {
        os << ' ' << kv.first << '=' << detail::quote_if_needed(kv.second);
    }
    std::lock_guard<std::mutex> lk(detail::log_mutex());
    std::cerr << os.str() << '\n';
}

/// Convenience severity wrappers (`Log::debug`, `Log::info`, `Log::warn`, `Log::error`).
struct Log {
    static void debug(const std::string &e, LogFields f = {}) { log(LogLevel::Debug, e, f); }
    static void info(const std::string &e, LogFields f = {}) { log(LogLevel::Info, e, f); }
    static void warn(const std::string &e, LogFields f = {}) { log(LogLevel::Warn, e, f); }
    static void error(const std::string &e, LogFields f = {}) { log(LogLevel::Error, e, f); }
};

} // namespace router
