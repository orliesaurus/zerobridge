use reqwest::blocking::{Client, Response};
use serde_json::Value;
use std::env;
use std::fs;
use std::io::{self, Read, Write};
use std::net::{Shutdown, TcpListener, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::Arc;
use std::thread;
use std::time::{Duration, Instant};

const DEFAULT_UPSTREAM: &str = "http://spark1.tailda45c.ts.net:8888/v1";
const LIMIT: usize = 16 * 1024 * 1024 - 1;
const TIMEOUT: Duration = Duration::from_secs(180);
const TEXT_PART_TYPES: [&str; 3] = ["input_text", "output_text", "text"];
const MESSAGE_ROLES: [&str; 5] = ["system", "developer", "user", "assistant", "tool"];

#[derive(Clone)]
struct Upstream {
    scheme: String,
    host: String,
    port: u16,
    base_path: String,
}

struct Config {
    port: u16,
    port_file: Option<PathBuf>,
    upstream: Upstream,
    timeout: Duration,
    limit: usize,
    stdout: bool,
}

#[derive(Clone)]
struct App {
    here: PathBuf,
    upstream: Upstream,
    timeout: Duration,
    limit: usize,
    stdout: bool,
}

struct ParsedRequest {
    method: String,
    target: String,
    headers: Vec<(String, String)>,
    body: Vec<u8>,
}

struct Headers {
    entries: Vec<(String, String)>,
}

impl Headers {
    fn new(entries: Vec<(String, String)>) -> Self {
        Self { entries }
    }

    fn get(&self, name: &str) -> Option<&str> {
        self.entries
            .iter()
            .find(|(key, _)| key.eq_ignore_ascii_case(name))
            .map(|(_, value)| value.as_str())
    }

    fn get_all(&self, name: &str) -> Vec<&str> {
        self.entries
            .iter()
            .filter(|(key, _)| key.eq_ignore_ascii_case(name))
            .map(|(_, value)| value.as_str())
            .collect()
    }
}

fn terminate_child(child: &mut Child) {
    let _ = child.kill();
    let _ = child.wait();
}

fn main() {
    unsafe {
        let _ = libc::setsid();
    }
    let _ = rustls::crypto::ring::default_provider().install_default();
    if let Err(message) = run() {
        eprintln!("{message}");
        std::process::exit(2);
    }
}

fn run() -> Result<(), String> {
    let config = parse_args()?;
    let here = env::current_exe()
        .ok()
        .and_then(|path| path.parent().map(Path::to_path_buf))
        .unwrap_or_else(|| PathBuf::from("."));
    for executable in [
        "request-convert",
        "response-convert",
        "response-stream-convert",
    ] {
        if !here.join(executable).is_file() {
            return Err(format!(
                "{executable} is missing; pack the ZeroLang converters first"
            ));
        }
    }
    let listener = TcpListener::bind(("127.0.0.1", config.port))
        .map_err(|err| format!("failed to bind 127.0.0.1:{}: {err}", config.port))?;
    let port = listener
        .local_addr()
        .map_err(|err| format!("failed to read bound port: {err}"))?
        .port();
    if let Some(path) = &config.port_file {
        write_port_file(path, port)?;
    }
    if config.stdout {
        println!("zerobridge listening on 127.0.0.1:{port}");
        let _ = io::stdout().flush();
    } else {
        eprintln!("zerobridge listening on 127.0.0.1:{port}");
    }
    let app = Arc::new(App {
        here,
        upstream: config.upstream,
        timeout: config.timeout,
        limit: config.limit,
        stdout: config.stdout,
    });
    for stream in listener.incoming() {
        match stream {
            Ok(stream) => {
                let app = Arc::clone(&app);
                thread::spawn(move || {
                    let _ = handle_connection(stream, app);
                });
            }
            Err(err) => eprintln!("zerobridge: accept failed: {err}"),
        }
    }
    Ok(())
}

fn parse_args() -> Result<Config, String> {
    let mut port: u16 = 18998;
    let mut port_file = None;
    let mut timeout = TIMEOUT;
    let mut limit = LIMIT;
    let mut stdout = false;
    let mut upstream = env::var("ZEROBRIDGE_UPSTREAM").unwrap_or_else(|_| DEFAULT_UPSTREAM.into());
    let mut args = env::args().skip(1);
    while let Some(arg) = args.next() {
        match arg.as_str() {
            "--port" => {
                let value = args
                    .next()
                    .ok_or_else(|| "argument --port: expected one argument".to_string())?;
                port = value
                    .parse()
                    .map_err(|_| format!("argument --port: invalid int value: '{value}'"))?;
            }
            "--port-file" => {
                port_file = Some(PathBuf::from(args.next().ok_or_else(|| {
                    "argument --port-file: expected one argument".to_string()
                })?));
            }
            "--upstream" => {
                upstream = args
                    .next()
                    .ok_or_else(|| "argument --upstream: expected one argument".to_string())?;
            }
            "--timeout" => {
                let value = args
                    .next()
                    .ok_or_else(|| "argument --timeout: expected one argument".to_string())?;
                let seconds: f64 = value
                    .parse()
                    .map_err(|_| format!("argument --timeout: invalid value: '{value}'"))?;
                if !seconds.is_finite() || seconds <= 0.0 {
                    return Err("argument --timeout: must be positive".into());
                }
                timeout = Duration::from_secs_f64(seconds);
            }
            "--limit" => {
                let value = args
                    .next()
                    .ok_or_else(|| "argument --limit: expected one argument".to_string())?;
                limit = value
                    .parse()
                    .map_err(|_| format!("argument --limit: invalid value: '{value}'"))?;
            }
            "--log-stdout" => stdout = true,
            "--print-json" => {
                let value = args
                    .next()
                    .ok_or_else(|| "argument --print-json: expected one argument".to_string())?;
                println!(
                    "{}",
                    serde_json::to_string(&value).map_err(|err| err.to_string())?
                );
                std::process::exit(0);
            }
            "--help" | "-h" => {
                println!("usage: zerobridge [--port PORT] [--port-file PATH] [--upstream URL]");
                std::process::exit(0);
            }
            other => return Err(format!("unrecognized arguments: {other}")),
        }
    }
    let upstream = parse_upstream(&upstream)?;
    Ok(Config {
        port,
        port_file,
        upstream,
        timeout,
        limit,
        stdout,
    })
}

fn parse_upstream(raw: &str) -> Result<Upstream, String> {
    let invalid = || {
        "upstream must be an http(s) base URL without credentials, query, or fragment".to_string()
    };
    let (scheme, rest) = raw.split_once("://").ok_or_else(invalid)?;
    if !scheme.eq_ignore_ascii_case("http") && !scheme.eq_ignore_ascii_case("https") {
        return Err(invalid());
    }
    if rest.contains('?') || rest.contains('#') {
        return Err(invalid());
    }
    let (authority, path) = match rest.find('/') {
        Some(index) => (&rest[..index], &rest[index..]),
        None => (rest, ""),
    };
    if authority.is_empty() || authority.contains('@') {
        return Err(invalid());
    }
    let (host, port) = if let Some(stripped) = authority.strip_prefix('[') {
        let end = stripped.find(']').ok_or_else(invalid)?;
        let host = &stripped[..end];
        let suffix = &stripped[end + 1..];
        let port = if suffix.is_empty() {
            default_port(scheme)
        } else if let Some(value) = suffix.strip_prefix(':') {
            value.parse().map_err(|_| invalid())?
        } else {
            return Err(invalid());
        };
        (host.to_string(), port)
    } else if let Some((host, value)) = authority.rsplit_once(':') {
        if host.is_empty() {
            return Err(invalid());
        }
        let port = value.parse().map_err(|_| invalid())?;
        (host.to_string(), port)
    } else {
        (authority.to_string(), default_port(scheme))
    };
    if host.is_empty() {
        return Err(invalid());
    }
    let base_path = path.trim_end_matches('/').to_string();
    Ok(Upstream {
        scheme: scheme.to_ascii_lowercase(),
        host,
        port,
        base_path,
    })
}

fn default_port(scheme: &str) -> u16 {
    if scheme.eq_ignore_ascii_case("https") {
        443
    } else {
        80
    }
}

fn write_port_file(path: &Path, port: u16) -> Result<(), String> {
    let mut file =
        fs::File::create(path).map_err(|err| format!("failed to write port file: {err}"))?;
    file.write_all(format!("{port}\n").as_bytes())
        .and_then(|_| file.sync_all())
        .map_err(|err| format!("failed to write port file: {err}"))
}

fn handle_connection(stream: TcpStream, app: Arc<App>) -> io::Result<()> {
    let _ = stream.set_read_timeout(Some(app.timeout));
    let _ = stream.set_write_timeout(Some(app.timeout));
    let mut reader = BufReader::new(stream.try_clone()?);
    let mut writer = stream;
    let request = match read_request(&mut reader, app.limit) {
        Ok(request) => request,
        Err(ReadError::Eof) => return Ok(()),
        Err(ReadError::Message(message)) => {
            let status = if message == "Request too large or empty" {
                413
            } else {
                400
            };
            let _ = write_fail(&mut writer, status, &message, true);
            return Ok(());
        }
    };
    log_message(
        &app,
        &format!("{} {} -> 200", request.method, path_of(&request.target)),
    );
    if request.method == "GET" {
        handle_get(&request, &mut writer, &app)?;
    } else if request.method == "POST" {
        handle_post(&request, &mut writer, &app)?;
    } else {
        write_fail(&mut writer, 405, "Method not allowed", true)?;
    }
    let _ = writer.shutdown(Shutdown::Both);
    Ok(())
}

enum ReadError {
    Eof,
    Message(String),
}

struct BufReader {
    stream: TcpStream,
    buffer: Vec<u8>,
}

impl BufReader {
    fn new(stream: TcpStream) -> Self {
        Self {
            stream,
            buffer: Vec::with_capacity(8192),
        }
    }

    fn read_more(&mut self) -> io::Result<usize> {
        let mut chunk = [0u8; 8192];
        let count = self.stream.read(&mut chunk)?;
        if count > 0 {
            self.buffer.extend_from_slice(&chunk[..count]);
        }
        Ok(count)
    }

    fn read_until(&mut self, needle: &[u8]) -> io::Result<Option<Vec<u8>>> {
        loop {
            if let Some(index) = find_bytes(&self.buffer, needle) {
                let line = self.buffer[..index].to_vec();
                self.buffer.drain(..index + needle.len());
                return Ok(Some(line));
            }
            if self.buffer.len() > 64 * 1024 {
                return Err(io::Error::new(
                    io::ErrorKind::InvalidData,
                    "header line too long",
                ));
            }
            if self.read_more()? == 0 {
                if self.buffer.is_empty() {
                    return Ok(None);
                }
                return Err(io::Error::new(
                    io::ErrorKind::UnexpectedEof,
                    "incomplete header",
                ));
            }
        }
    }

    fn read_exact_bytes(&mut self, length: usize) -> io::Result<Option<Vec<u8>>> {
        while self.buffer.len() < length {
            if self.read_more()? == 0 {
                return Ok(None);
            }
        }
        let result = self.buffer[..length].to_vec();
        self.buffer.drain(..length);
        Ok(Some(result))
    }
}

fn find_bytes(haystack: &[u8], needle: &[u8]) -> Option<usize> {
    haystack
        .windows(needle.len())
        .position(|window| window == needle)
}

fn read_request(reader: &mut BufReader, limit: usize) -> Result<ParsedRequest, ReadError> {
    let first = match reader.read_until(b"\r\n") {
        Ok(Some(line)) => line,
        Ok(None) => return Err(ReadError::Eof),
        Err(_) => return Err(ReadError::Eof),
    };
    let first = String::from_utf8_lossy(&first).into_owned();
    let mut parts = first.split_whitespace();
    let method = parts
        .next()
        .ok_or_else(|| ReadError::Message("Malformed request".into()))?
        .to_string();
    let target = parts
        .next()
        .ok_or_else(|| ReadError::Message("Malformed request".into()))?
        .to_string();
    let mut headers = Vec::new();
    loop {
        let line = reader
            .read_until(b"\r\n")
            .map_err(|_| ReadError::Message("Malformed request".into()))?
            .ok_or_else(|| ReadError::Message("Malformed request".into()))?;
        if line.is_empty() {
            break;
        }
        let line = String::from_utf8_lossy(&line).into_owned();
        if let Some((name, value)) = line.split_once(':') {
            headers.push((name.trim().to_string(), value.trim().to_string()));
        }
    }
    let header_map = Headers::new(headers.clone());
    if method == "POST" {
        let lengths = header_map.get_all("Content-Length");
        if lengths.len() != 1 || !header_map.get_all("Transfer-Encoding").is_empty() {
            return Err(ReadError::Message(
                "Expected one Content-Length and no Transfer-Encoding".into(),
            ));
        }
        let length: usize = lengths[0]
            .parse()
            .map_err(|_| ReadError::Message("Invalid Content-Length".into()))?;
        if length == 0 || length > limit {
            return Err(ReadError::Message("Request too large or empty".into()));
        }
        let body = reader
            .read_exact_bytes(length)
            .map_err(|_| ReadError::Message("Incomplete request".into()))?
            .ok_or_else(|| ReadError::Message("Incomplete request".into()))?;
        return Ok(ParsedRequest {
            method,
            target,
            headers,
            body,
        });
    }
    Ok(ParsedRequest {
        method,
        target,
        headers,
        body: Vec::new(),
    })
}

fn handle_get(request: &ParsedRequest, writer: &mut TcpStream, app: &App) -> io::Result<()> {
    if request.target == "/health/liveliness" {
        return write_response(
            writer,
            200,
            "text/plain; charset=utf-8",
            b"zerobridge\n",
            false,
        );
    }
    if path_of(&request.target) != "/v1/models" {
        return write_fail(writer, 404, "Unknown endpoint", true);
    }
    let headers = Headers::new(request.headers.clone());
    let authorization = headers.get("Authorization");
    let url = app.upstream.url("/models");
    let response = match upstream_get(&url, authorization, app.timeout) {
        Ok(response) => response,
        Err(UpstreamError::Timeout) => {
            log_message(app, "model discovery failed: upstream timeout");
            return write_fail(writer, 504, "Upstream timed out", true);
        }
        Err(UpstreamError::Other(kind)) => {
            log_message(app, &format!("model discovery failed: upstream {kind}"));
            return write_fail(writer, 502, "Upstream connection failed", true);
        }
    };
    let status = response.status().as_u16();
    if status != 200 {
        log_message(
            app,
            &format!("model discovery rejected by upstream HTTP {status}"),
        );
        let mapped = if (400..600).contains(&status) {
            status
        } else {
            502
        };
        return write_fail(writer, mapped, &upstream_error_message(status), true);
    }
    let content_type = response
        .headers()
        .get("content-type")
        .and_then(|value| value.to_str().ok())
        .unwrap_or("application/json")
        .to_string();
    let body = match read_body_limited(response, app.limit) {
        Ok(body) => body,
        Err(BodyError::TooLarge) => {
            return write_fail(writer, 502, "Upstream response too large", true)
        }
        Err(_) => return write_fail(writer, 502, "Upstream connection failed", true),
    };
    write_response(writer, 200, &content_type, &body, false)
}

fn handle_post(request: &ParsedRequest, writer: &mut TcpStream, app: &App) -> io::Result<()> {
    if request.target != "/v1/responses" {
        return write_fail(writer, 404, "Unknown endpoint", true);
    }
    let request_json: Value = match serde_json::from_slice(&request.body) {
        Ok(value) => value,
        Err(_) => return write_fail(writer, 400, "Invalid JSON request", true),
    };
    if let Err(message) = validate_responses_request(&request_json) {
        return write_fail(writer, 400, &message, true);
    }
    let converted = match run_converter(
        &app.here.join("request-convert"),
        &request.body,
        app.timeout,
    ) {
        Ok(output) => output,
        Err(ConverterError::Timeout) => {
            log_message(app, "request conversion failed: timeout");
            return write_fail(writer, 504, "Request conversion timed out", true);
        }
        Err(ConverterError::Unavailable) => {
            log_message(app, "request conversion failed: unavailable");
            return write_fail(writer, 502, "Request converter unavailable", true);
        }
        Err(ConverterError::Exit(code)) => {
            log_message(app, &format!("request conversion failed: exit {code}"));
            return write_fail(writer, 400, "Unsupported Responses request", true);
        }
    };
    let decoded = match decode_chunks(&converted) {
        Ok(data) => data,
        Err(_) => {
            log_message(app, "request conversion failed: invalid mapping");
            return write_fail(writer, 400, "Invalid or unsupported tool mapping", true);
        }
    };
    let mapped: Value = match serde_json::from_slice(&decoded) {
        Ok(value) => value,
        Err(_) => {
            log_message(app, "request conversion failed: invalid mapping");
            return write_fail(writer, 400, "Invalid or unsupported tool mapping", true);
        }
    };
    if let Err(message) = validate_mapping(&mapped) {
        log_message(app, "request conversion failed: invalid mapping");
        return write_fail(writer, 400, &message, true);
    }
    let headers = Headers::new(request.headers.clone());
    let authorization = headers.get("Authorization");
    let url = app.upstream.url("/chat/completions");
    let client = match http_client(app.timeout) {
        Ok(client) => client,
        Err(err) => {
            log_message(
                app,
                &format!("upstream connection failed: {}", kind_name(&err)),
            );
            return write_fail(writer, 502, "Upstream connection failed", true);
        }
    };
    let mut request_builder = client
        .post(&url)
        .header("Content-Type", "application/json")
        .header("Transfer-Encoding", "chunked");
    if let Some(value) = authorization {
        request_builder = request_builder.header("Authorization", value);
    }
    let upstream = match request_builder.body(decoded).send() {
        Ok(response) => response,
        Err(err) if err.is_timeout() => {
            log_message(app, "upstream connection failed: timeout");
            return write_fail(writer, 504, "Upstream timed out", true);
        }
        Err(err) => {
            log_message(
                app,
                &format!("upstream connection failed: {}", kind_name(&err)),
            );
            return write_fail(writer, 502, "Upstream connection failed", true);
        }
    };
    let status = upstream.status().as_u16();
    if status != 200 {
        log_message(app, &format!("upstream rejected request: HTTP {status}"));
        let mapped = if (400..600).contains(&status) {
            status
        } else {
            502
        };
        return write_fail(writer, mapped, &upstream_error_message(status), true);
    }
    let content_type = upstream
        .headers()
        .get("content-type")
        .and_then(|value| value.to_str().ok())
        .unwrap_or("")
        .to_ascii_lowercase();
    if content_type.starts_with("text/event-stream") {
        return proxy_stream(upstream, writer, app);
    }
    let body = match read_body_limited(upstream, app.limit) {
        Ok(body) => body,
        Err(BodyError::TooLarge) => {
            log_message(app, "upstream response failed: too large");
            return write_fail(writer, 502, "Upstream response too large", true);
        }
        Err(BodyError::Timeout) => {
            log_message(app, "upstream read failed: timeout");
            return write_fail(writer, 504, "Upstream timed out", true);
        }
        Err(_) => {
            log_message(app, "upstream read failed: truncated response");
            return write_fail(writer, 502, "Truncated upstream response", true);
        }
    };
    let upstream_json: Value = match serde_json::from_slice(&body) {
        Ok(value) => value,
        Err(_) => {
            log_message(app, "upstream response failed: malformed JSON");
            return write_fail(writer, 502, "Malformed upstream response", true);
        }
    };
    if let Err(message) = validate_chat_response(&upstream_json) {
        log_message(app, "upstream response failed: validation");
        return write_fail(writer, 502, &message, true);
    }
    let converted = match run_converter(&app.here.join("response-convert"), &body, app.timeout) {
        Ok(output) => output,
        Err(ConverterError::Timeout) => {
            log_message(app, "response conversion failed: timeout");
            return write_fail(writer, 504, "Response conversion timed out", true);
        }
        Err(ConverterError::Unavailable) => {
            log_message(app, "response conversion failed: unavailable");
            return write_fail(writer, 502, "Response converter unavailable", true);
        }
        Err(ConverterError::Exit(code)) => {
            log_message(app, &format!("response conversion failed: exit {code}"));
            return write_fail(writer, 502, "Malformed upstream response", true);
        }
    };
    write_sse_chunks(writer, &converted)
}

fn proxy_stream(upstream: Response, writer: &mut TcpStream, app: &App) -> io::Result<()> {
    let converter = app.here.join("response-stream-convert");
    if !converter.is_file() {
        return write_fail(writer, 502, "Streaming converter is missing", true);
    }
    let mut child = match Command::new(&converter)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
    {
        Ok(child) => child,
        Err(_) => return write_fail(writer, 502, "Failed to start streaming converter", true),
    };
    write_response_head(
        writer,
        200,
        &[
            ("Content-Type", "text/event-stream"),
            ("Transfer-Encoding", "chunked"),
            ("Connection", "close"),
        ],
    )?;
    let stdout = child.stdout.take().expect("stdout pipe");
    let mut converter_stdin = child.stdin.take().expect("stdin pipe");
    let mut reader = BodyReader::new(upstream);
    let mut pending = Vec::new();
    let mut event_data: Vec<Vec<u8>> = Vec::new();
    let mut done = false;
    let mut failed = false;
    let mut stage: Option<String> = None;
    let client_writer = writer.try_clone()?;
    let output_thread = thread::spawn(move || -> Result<(), io::Error> {
        let mut converter_stdout = stdout;
        let mut client = client_writer;
        let mut buffer = [0u8; 4096];
        loop {
            let count = converter_stdout.read(&mut buffer)?;
            if count == 0 {
                return Ok(());
            }
            write_chunk(&mut client, &buffer[..count])?;
            client.flush()?;
        }
    });

    while !done && !failed {
        let chunk = match reader.read_chunk() {
            Ok(Some(chunk)) => chunk,
            Ok(None) => {
                if pending.trim_ascii() == b"data: [DONE]" || pending.trim_ascii() == b"data:[DONE]"
                {
                    done = true;
                } else if stage.is_none() {
                    stage = Some("truncated_stream".into());
                }
                break;
            }
            Err(BodyError::Timeout) => {
                failed = true;
                stage = Some("upstream_timeout".into());
                break;
            }
            Err(_) => {
                failed = true;
                stage = Some("upstream_error".into());
                break;
            }
        };
        pending.extend_from_slice(&chunk);
        while let Some(index) = pending.iter().position(|byte| *byte == b'\n') {
            let mut line = pending[..index].to_vec();
            pending.drain(..=index);
            while line.last() == Some(&b'\r') {
                line.pop();
            }
            if line.is_empty() {
                if !event_data.is_empty() {
                    let payload = join_with_space(&event_data);
                    event_data.clear();
                    if payload.trim_ascii() == b"[DONE]" {
                        done = true;
                        break;
                    }
                    if !payload.is_empty() {
                        if validate_stream_chunk(&payload).is_err() {
                            failed = true;
                            stage = Some("malformed_or_unsupported_upstream_chunk".into());
                            break;
                        }
                        if converter_stdin.write_all(b"D").is_err()
                            || converter_stdin.write_all(&payload).is_err()
                            || converter_stdin.write_all(b"\n").is_err()
                            || converter_stdin.flush().is_err()
                        {
                            failed = true;
                            stage = Some("converter_write_failed".into());
                            break;
                        }
                    }
                }
            } else if let Some(value) = line.strip_prefix(b"data:") {
                let value = value.strip_prefix(b" ").unwrap_or(value);
                event_data.push(value.to_vec());
            }
        }
    }

    let mut sent_done = false;
    if done && !failed && stage.is_none() {
        if converter_stdin
            .write_all(b"E\n")
            .and_then(|_| converter_stdin.flush())
            .is_ok()
        {
            sent_done = true;
        }
    } else if converter_stdin
        .write_all(b"X\n")
        .and_then(|_| converter_stdin.flush())
        .is_err()
        && stage.is_none()
    {
        stage = Some("converter_failed".into());
    }
    drop(converter_stdin);
    let status = wait_child(&mut child, Duration::from_secs(5));
    let output_result = output_thread
        .join()
        .unwrap_or(Err(io::Error::other("reader panicked")));
    if status.is_none() {
        terminate_child(&mut child);
        failed = true;
        if stage.is_none() {
            stage = Some("converter_timeout".into());
        }
    }
    if let Some(code) = status {
        if code != 0 && stage.is_none() {
            stage = Some("converter_failed".into());
        }
    }
    if let Some(stage) = stage {
        log_message(app, &format!("streaming failed: {stage}"));
    }
    if let Err(err) = output_result {
        log_message(
            app,
            &format!("streaming failed: client_disconnect_{}", kind_name(&err)),
        );
    }
    if !failed && sent_done && status == Some(0) {
        let _ = writer.write_all(b"0\r\n\r\n");
        let _ = writer.flush();
    }
    Ok(())
}

struct BodyReader {
    body: Response,
}

impl BodyReader {
    fn new(body: Response) -> Self {
        Self { body }
    }

    fn read_chunk(&mut self) -> Result<Option<Vec<u8>>, BodyError> {
        let mut chunk = vec![0u8; 4096];
        match self.body.read(&mut chunk) {
            Ok(0) => Ok(None),
            Ok(count) => Ok(Some(chunk[..count].to_vec())),
            Err(err) => Err(classify_io_error(err)),
        }
    }
}

fn classify_io_error(err: io::Error) -> BodyError {
    if err.kind() == io::ErrorKind::TimedOut {
        BodyError::Timeout
    } else {
        BodyError::Other
    }
}

fn wait_child(child: &mut Child, timeout: Duration) -> Option<i32> {
    let deadline = Instant::now() + timeout;
    loop {
        match child.try_wait() {
            Ok(Some(status)) => return status.code(),
            Ok(None) if Instant::now() < deadline => thread::sleep(Duration::from_millis(5)),
            _ => return None,
        }
    }
}

fn write_chunk(writer: &mut TcpStream, data: &[u8]) -> io::Result<()> {
    write!(writer, "{:x}\r\n", data.len())?;
    writer.write_all(data)?;
    writer.write_all(b"\r\n")
}

fn join_with_space(parts: &[Vec<u8>]) -> Vec<u8> {
    let mut output = Vec::new();
    for (index, part) in parts.iter().enumerate() {
        if index > 0 {
            output.push(b' ');
        }
        output.extend_from_slice(part);
    }
    output
}

fn read_body_limited(mut body: Response, limit: usize) -> Result<Vec<u8>, BodyError> {
    let mut output = Vec::new();
    let mut chunk = [0u8; 8192];
    loop {
        match body.read(&mut chunk) {
            Ok(0) => return Ok(output),
            Ok(count) => {
                if output.len() + count > limit {
                    return Err(BodyError::TooLarge);
                }
                output.extend_from_slice(&chunk[..count]);
            }
            Err(err) => return Err(classify_io_error(err)),
        }
    }
}

enum BodyError {
    TooLarge,
    Timeout,
    Other,
}

enum ConverterError {
    Timeout,
    Unavailable,
    Exit(i32),
}

fn run_converter(path: &Path, input: &[u8], timeout: Duration) -> Result<Vec<u8>, ConverterError> {
    let mut child = Command::new(path)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .map_err(|_| ConverterError::Unavailable)?;
    let mut stdin = child.stdin.take().expect("stdin");
    let input = input.to_vec();
    let writer = thread::spawn(move || {
        let _ = stdin.write_all(&input);
    });
    let output = read_all(child.stdout.take().expect("stdout"));
    let status = wait_child(&mut child, timeout);
    if status.is_none() {
        terminate_child(&mut child);
        let _ = writer.join();
        return Err(ConverterError::Timeout);
    }
    let _ = writer.join();
    match status {
        Some(0) => Ok(output.unwrap_or_default()),
        Some(code) => Err(ConverterError::Exit(code)),
        None => Err(ConverterError::Timeout),
    }
}

fn read_all(mut reader: impl Read) -> io::Result<Vec<u8>> {
    let mut output = Vec::new();
    reader.read_to_end(&mut output)?;
    Ok(output)
}

fn write_fail(writer: &mut TcpStream, status: u16, message: &str, close: bool) -> io::Result<()> {
    write_response(
        writer,
        status,
        "text/plain; charset=utf-8",
        format!("{message}\n").as_bytes(),
        close,
    )
}

fn write_response(
    writer: &mut TcpStream,
    status: u16,
    content_type: &str,
    body: &[u8],
    close: bool,
) -> io::Result<()> {
    let mut headers = vec![
        ("Content-Type", content_type.to_string()),
        ("Content-Length", body.len().to_string()),
    ];
    if close {
        headers.push(("Connection", "close".into()));
    }
    let refs: Vec<(&str, &str)> = headers
        .iter()
        .map(|(key, value)| (*key, value.as_str()))
        .collect();
    write_response_head(writer, status, &refs)?;
    writer.write_all(body)?;
    writer.flush()
}

fn write_response_head(
    writer: &mut TcpStream,
    status: u16,
    headers: &[(&str, &str)],
) -> io::Result<()> {
    let reason = match status {
        200 => "OK",
        400 => "Bad Request",
        404 => "Not Found",
        405 => "Method Not Allowed",
        408 => "Request Timeout",
        413 => "Payload Too Large",
        502 => "Bad Gateway",
        504 => "Gateway Timeout",
        _ => "Error",
    };
    write!(writer, "HTTP/1.1 {status} {reason}\r\n")?;
    for (name, value) in headers {
        write!(writer, "{name}: {value}\r\n")?;
    }
    writer.write_all(b"\r\n")
}

fn write_sse_chunks(writer: &mut TcpStream, body: &[u8]) -> io::Result<()> {
    write_response_head(
        writer,
        200,
        &[
            ("Content-Type", "text/event-stream"),
            ("Transfer-Encoding", "chunked"),
            ("Connection", "close"),
        ],
    )?;
    if !body.is_empty() {
        writer.write_all(body)?;
    }
    writer.flush()
}

fn log_message(app: &App, message: &str) {
    if app.stdout {
        println!("zerobridge: {message}");
        let _ = io::stdout().flush();
    } else {
        eprintln!("zerobridge: {message}");
    }
}

fn path_of(target: &str) -> &str {
    target.split('?').next().unwrap_or(target)
}

fn upstream_error_message(status: u16) -> String {
    match status {
        401 | 403 => format!("Upstream authentication failed (HTTP {status})"),
        429 => format!("Upstream rate limit exceeded (HTTP {status})"),
        500..=599 => format!("Upstream server error (HTTP {status})"),
        400..=499 => format!("Upstream rejected request (HTTP {status})"),
        _ => format!("Upstream returned HTTP {status}"),
    }
}

impl Upstream {
    fn url(&self, suffix: &str) -> String {
        format!(
            "{}://{}:{}{}{}",
            self.scheme, self.host, self.port, self.base_path, suffix
        )
    }
}

fn http_client(timeout: Duration) -> Result<Client, reqwest::Error> {
    Client::builder()
        .timeout(timeout)
        .no_proxy()
        .redirect(reqwest::redirect::Policy::none())
        .build()
}

fn upstream_get(
    url: &str,
    authorization: Option<&str>,
    timeout: Duration,
) -> Result<Response, UpstreamError> {
    let client = http_client(timeout).map_err(|err| UpstreamError::Other(kind_name(&err)))?;
    let mut request = client.get(url);
    if let Some(value) = authorization {
        request = request.header("Authorization", value);
    }
    match request.send() {
        Ok(response) => Ok(response),
        Err(err) if err.is_timeout() => Err(UpstreamError::Timeout),
        Err(err) => Err(UpstreamError::Other(kind_name(&err))),
    }
}

enum UpstreamError {
    Timeout,
    Other(&'static str),
}

fn kind_name<E: std::fmt::Debug>(err: &E) -> &'static str {
    let text = format!("{err:?}");
    if text.contains("Timeout") || text.contains("TimedOut") {
        "Timeout"
    } else if text.contains("Connection") || text.contains("Connect") {
        "ConnectionError"
    } else {
        "Error"
    }
}

fn validate_responses_request(payload: &Value) -> Result<(), String> {
    let object = payload
        .as_object()
        .ok_or_else(|| "Invalid request".to_string())?;
    if object.get("stream") != Some(&Value::Bool(true)) {
        return Err("Only streaming Responses requests are supported".into());
    }
    match object.get("model") {
        Some(Value::String(model)) if !model.trim().is_empty() => {}
        _ => return Err("Invalid or missing model".into()),
    }
    let items = object
        .get("input")
        .and_then(Value::as_array)
        .ok_or_else(|| "Invalid or missing input".to_string())?;
    for item in items {
        let item = item
            .as_object()
            .ok_or_else(|| "Invalid input item".to_string())?;
        let kind = item.get("type").and_then(Value::as_str).unwrap_or("");
        match kind {
            "message" => {
                let role = item.get("role").and_then(Value::as_str).unwrap_or("");
                if !MESSAGE_ROLES.contains(&role) {
                    return Err("Unsupported message role".into());
                }
                let content = item
                    .get("content")
                    .and_then(Value::as_array)
                    .ok_or_else(|| "Unsupported message content".to_string())?;
                for part in content {
                    let part = part
                        .as_object()
                        .ok_or_else(|| "Unsupported non-text message content".to_string())?;
                    let part_type = part.get("type").and_then(Value::as_str).unwrap_or("");
                    if !TEXT_PART_TYPES.contains(&part_type)
                        || part.get("text").and_then(Value::as_str).is_none()
                    {
                        return Err("Unsupported non-text message content".into());
                    }
                }
            }
            "function_call" => {
                if item
                    .get("call_id")
                    .and_then(Value::as_str)
                    .map(str::is_empty)
                    .unwrap_or(true)
                    || item
                        .get("name")
                        .and_then(Value::as_str)
                        .map(str::is_empty)
                        .unwrap_or(true)
                    || item.get("arguments").and_then(Value::as_str).is_none()
                {
                    return Err("Invalid function_call item".into());
                }
                if let Some(namespace) = item.get("namespace") {
                    if namespace.as_str().is_none() {
                        return Err("Invalid function_call item".into());
                    }
                }
            }
            "function_call_output" => {
                if item
                    .get("call_id")
                    .and_then(Value::as_str)
                    .map(str::is_empty)
                    .unwrap_or(true)
                    || item.get("output").and_then(Value::as_str).is_none()
                {
                    return Err("Unsupported function_call_output content".into());
                }
            }
            _ => return Err("Unsupported input item type".into()),
        }
    }
    if let Some(tools) = object.get("tools") {
        let tools = tools
            .as_array()
            .ok_or_else(|| "Invalid tools definition".to_string())?;
        for tool in tools {
            let tool = tool
                .as_object()
                .ok_or_else(|| "Invalid tools definition".to_string())?;
            let kind = tool.get("type").and_then(Value::as_str).unwrap_or("");
            match kind {
                "function" => {
                    if tool
                        .get("name")
                        .and_then(Value::as_str)
                        .map(str::is_empty)
                        .unwrap_or(true)
                    {
                        return Err("Invalid tools definition".into());
                    }
                    if let Some(parameters) = tool.get("parameters") {
                        if parameters.as_object().is_none() {
                            return Err("Invalid tools definition".into());
                        }
                    }
                }
                "namespace" => {
                    if tool
                        .get("name")
                        .and_then(Value::as_str)
                        .map(str::is_empty)
                        .unwrap_or(true)
                    {
                        return Err("Invalid tools definition".into());
                    }
                    let nested = tool
                        .get("tools")
                        .and_then(Value::as_array)
                        .ok_or_else(|| "Invalid tools definition".to_string())?;
                    for inner in nested {
                        let inner = inner
                            .as_object()
                            .ok_or_else(|| "Invalid tools definition".to_string())?;
                        if inner.get("type").and_then(Value::as_str) != Some("function")
                            || inner
                                .get("name")
                                .and_then(Value::as_str)
                                .map(str::is_empty)
                                .unwrap_or(true)
                        {
                            return Err("Invalid tools definition".into());
                        }
                        if let Some(parameters) = inner.get("parameters") {
                            if parameters.as_object().is_none() {
                                return Err("Invalid tools definition".into());
                            }
                        }
                    }
                }
                _ => return Err("Unsupported tool type".into()),
            }
        }
    }
    Ok(())
}

fn validate_chat_response(payload: &Value) -> Result<(), String> {
    let object = payload
        .as_object()
        .ok_or_else(|| "Malformed upstream response".to_string())?;
    let choices = object
        .get("choices")
        .and_then(Value::as_array)
        .filter(|choices| choices.len() == 1)
        .ok_or_else(|| "Malformed upstream response".to_string())?;
    let choice = choices[0]
        .as_object()
        .ok_or_else(|| "Malformed upstream response".to_string())?;
    let message = choice
        .get("message")
        .and_then(Value::as_object)
        .ok_or_else(|| "Malformed upstream response".to_string())?;
    let content = message.get("content");
    if let Some(content) = content {
        if !content.is_null() && content.as_str().is_none() {
            return Err("Unsupported upstream response content".into());
        }
    }
    let calls = message.get("tool_calls");
    if let Some(calls) = calls {
        if !calls.is_null() {
            let calls = calls
                .as_array()
                .ok_or_else(|| "Malformed upstream response".to_string())?;
            for call in calls {
                let call = call
                    .as_object()
                    .ok_or_else(|| "Malformed upstream response".to_string())?;
                let function = call
                    .get("function")
                    .and_then(Value::as_object)
                    .ok_or_else(|| "Malformed upstream response".to_string())?;
                if call
                    .get("id")
                    .and_then(Value::as_str)
                    .map(str::is_empty)
                    .unwrap_or(true)
                    || call.get("type").and_then(Value::as_str) != Some("function")
                    || function
                        .get("name")
                        .and_then(Value::as_str)
                        .map(str::is_empty)
                        .unwrap_or(true)
                    || function.get("arguments").and_then(Value::as_str).is_none()
                {
                    return Err("Malformed upstream response".into());
                }
            }
        }
    }
    let has_calls = calls
        .and_then(Value::as_array)
        .map(|items| !items.is_empty())
        .unwrap_or(false);
    if content.map(Value::is_null).unwrap_or(true) && !has_calls {
        return Err("Malformed upstream response".into());
    }
    validate_usage(object.get("usage"))
}

fn validate_stream_chunk(payload: &[u8]) -> Result<(), String> {
    let value: Value =
        serde_json::from_slice(payload).map_err(|_| "Malformed upstream JSON chunk".to_string())?;
    let object = value
        .as_object()
        .ok_or_else(|| "Malformed upstream JSON chunk".to_string())?;
    if let Some(choices) = object.get("choices") {
        if !choices.is_null() {
            let choices = choices
                .as_array()
                .ok_or_else(|| "Malformed upstream response choices".to_string())?;
            if choices.len() > 1 {
                return Err("Malformed upstream response choices".into());
            }
            if let Some(choice) = choices.first() {
                let choice = choice
                    .as_object()
                    .ok_or_else(|| "Malformed upstream response choices".to_string())?;
                if let Some(delta) = choice.get("delta") {
                    if !delta.is_null() {
                        let delta = delta
                            .as_object()
                            .ok_or_else(|| "Malformed upstream response choices".to_string())?;
                        if let Some(content) = delta.get("content") {
                            if !content.is_null() && content.as_str().is_none() {
                                return Err("Unsupported upstream response content".into());
                            }
                        }
                        if let Some(calls) = delta.get("tool_calls") {
                            if !calls.is_null() && calls.as_array().is_none() {
                                return Err("Malformed upstream response tool calls".into());
                            }
                        }
                    }
                }
            }
        }
    }
    validate_usage(object.get("usage"))
}

fn validate_usage(usage: Option<&Value>) -> Result<(), String> {
    if let Some(usage) = usage {
        if usage.is_null() {
            return Ok(());
        }
        let usage = usage
            .as_object()
            .ok_or_else(|| "Malformed upstream response usage".to_string())?;
        for key in ["prompt_tokens", "completion_tokens", "total_tokens"] {
            match usage.get(key) {
                Some(Value::Number(number))
                    if number.as_i64().map(|value| value >= 0).unwrap_or(false) => {}
                _ => return Err("Malformed upstream response usage".into()),
            }
        }
    }
    Ok(())
}

fn validate_mapping(payload: &Value) -> Result<(), String> {
    let object = payload
        .as_object()
        .ok_or_else(|| "invalid converted request".to_string())?;
    if let Some(tools) = object.get("tools") {
        if !tools.is_null() {
            let tools = tools
                .as_array()
                .ok_or_else(|| "invalid tools".to_string())?;
            let mut seen = std::collections::HashSet::new();
            for tool in tools {
                let tool = tool.as_object().ok_or_else(|| "invalid tool".to_string())?;
                if tool.get("type").and_then(Value::as_str) != Some("function") {
                    return Err("invalid tool".into());
                }
                let function = tool
                    .get("function")
                    .and_then(Value::as_object)
                    .ok_or_else(|| "invalid function tool".to_string())?;
                let name = function
                    .get("name")
                    .and_then(Value::as_str)
                    .ok_or_else(|| "invalid mapped tool name".to_string())?;
                if !valid_name(name) {
                    return Err("invalid mapped tool name".into());
                }
                if !seen.insert(name.to_string()) {
                    return Err("duplicate mapped tool name".into());
                }
            }
        }
    }
    if let Some(messages) = object.get("messages") {
        if !messages.is_null() {
            let messages = messages
                .as_array()
                .ok_or_else(|| "invalid messages".to_string())?;
            for message in messages {
                let message = message
                    .as_object()
                    .ok_or_else(|| "invalid message".to_string())?;
                let calls = message.get("tool_calls");
                if calls.is_none() || calls == Some(&Value::Null) {
                    continue;
                }
                let calls = calls
                    .and_then(Value::as_array)
                    .ok_or_else(|| "invalid tool_calls".to_string())?;
                for call in calls {
                    let call = call
                        .as_object()
                        .ok_or_else(|| "invalid tool call".to_string())?;
                    let function = call
                        .get("function")
                        .and_then(Value::as_object)
                        .ok_or_else(|| "invalid tool call function".to_string())?;
                    let name = function
                        .get("name")
                        .and_then(Value::as_str)
                        .ok_or_else(|| "invalid mapped tool call name".to_string())?;
                    if !valid_name(name) {
                        return Err("invalid mapped tool call name".into());
                    }
                }
            }
        }
    }
    Ok(())
}

fn valid_name(name: &str) -> bool {
    (1..=64).contains(&name.len())
        && name
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || byte == b'_' || byte == b'-')
}

fn decode_chunks(data: &[u8]) -> Result<Vec<u8>, String> {
    let mut output = Vec::new();
    let mut rest = data;
    loop {
        let index = rest
            .windows(2)
            .position(|window| window == b"\r\n")
            .ok_or_else(|| "truncated chunk header".to_string())?;
        let size_text =
            std::str::from_utf8(&rest[..index]).map_err(|_| "invalid chunk size".to_string())?;
        let size =
            usize::from_str_radix(size_text, 16).map_err(|_| "invalid chunk size".to_string())?;
        rest = &rest[index + 2..];
        if size == 0 {
            return Ok(output);
        }
        if rest.len() < size + 2 || &rest[size..size + 2] != b"\r\n" {
            return Err("truncated chunk body".into());
        }
        output.extend_from_slice(&rest[..size]);
        rest = &rest[size + 2..];
    }
}
