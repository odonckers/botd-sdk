//! The agent as an app drives it, against a local OpenAI-compatible server:
//! a chat that streams and resumes from its file, the app's own tool, and a
//! cancel.

use std::fmt::Write as _;
use std::sync::{Arc, Mutex};

use bitloop_ffi::{
    Agent, Api, BitloopError, Event, Listener, Provider, ToolDef, ToolHandler, ToolResult,
};
use serde_json::{Value, json};
use tokio::io::{AsyncReadExt as _, AsyncWriteExt as _};
use tokio::net::TcpListener;
use tokio::sync::mpsc;

/// One answer of the fake server.
struct Answer {
    content_type: &'static str,
    body: String,
    /// Keep the connection open after the body, as a model still writing.
    hang: bool,
}

fn stream(chunks: &[Value]) -> Answer {
    let mut body = String::new();
    for chunk in chunks {
        let _ = write!(body, "data: {chunk}\n\n");
    }
    body.push_str("data: [DONE]\n\n");
    Answer {
        content_type: "text/event-stream",
        body,
        hang: false,
    }
}

/// A streamed answer of one text chunk.
fn says(text: &str) -> Answer {
    stream(&[
        json!({"choices": [{"index": 0, "delta": {"content": text}}]}),
        json!({"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 10, "completion_tokens": 2}}),
    ])
}

/// Answers each request with the next of `answers`, and keeps each request
/// as its path and its JSON body.
async fn serve(answers: Vec<Answer>) -> (String, Arc<Mutex<Vec<(String, Value)>>>) {
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    let seen = Arc::new(Mutex::new(Vec::new()));
    let log = Arc::clone(&seen);
    tokio::spawn(async move {
        let mut open = Vec::new();
        for answer in answers {
            let (mut socket, _) = listener.accept().await.unwrap();
            let mut buf = Vec::new();
            let mut chunk = [0u8; 4096];
            let (path, body) = loop {
                let n = socket.read(&mut chunk).await.unwrap();
                buf.extend_from_slice(&chunk[..n]);
                let Some(end) = buf.windows(4).position(|w| w == b"\r\n\r\n") else {
                    continue;
                };
                let head = String::from_utf8_lossy(&buf[..end]).to_ascii_lowercase();
                let path = head.split(' ').nth(1).unwrap_or_default().to_owned();
                let length: usize = head
                    .lines()
                    .find_map(|l| l.strip_prefix("content-length:"))
                    .map_or(0, |v| v.trim().parse().unwrap());
                if buf.len() >= end + 4 + length {
                    break (path, buf[end + 4..end + 4 + length].to_vec());
                }
            };
            let body = serde_json::from_slice(&body).unwrap_or(Value::Null);
            log.lock().unwrap().push((path, body));
            let head = format!(
                "HTTP/1.1 200 OK\r\ncontent-type: {}\r\nconnection: close\r\n\r\n",
                answer.content_type
            );
            socket.write_all(head.as_bytes()).await.unwrap();
            socket.write_all(answer.body.as_bytes()).await.unwrap();
            if answer.hang {
                socket.flush().await.unwrap();
                open.push(socket);
            } else {
                socket.shutdown().await.unwrap();
            }
        }
        // The hanging connections stay open until the test ends.
        std::future::pending::<()>().await;
        drop(open);
    });
    (format!("http://{addr}/v1"), seen)
}

/// Keeps every event, and hands each to a channel too.
struct Events {
    seen: Mutex<Vec<Event>>,
    tx: mpsc::UnboundedSender<Event>,
}

impl Events {
    fn new() -> (Arc<Self>, mpsc::UnboundedReceiver<Event>) {
        let (tx, rx) = mpsc::unbounded_channel();
        (
            Arc::new(Self {
                seen: Mutex::new(Vec::new()),
                tx,
            }),
            rx,
        )
    }

    fn text(&self) -> String {
        self.seen
            .lock()
            .unwrap()
            .iter()
            .filter_map(|e| match e {
                Event::Text { text, .. } => Some(text.as_str()),
                _ => None,
            })
            .collect()
    }
}

impl Listener for Events {
    fn on_event(&self, event: Event) {
        self.seen.lock().unwrap().push(event.clone());
        let _ = self.tx.send(event);
    }
}

/// An app with one tool, `clock`, that records its calls.
#[derive(Default)]
struct Clock {
    calls: Mutex<Vec<(String, String)>>,
}

#[async_trait::async_trait]
impl ToolHandler for Clock {
    fn list(&self) -> Vec<ToolDef> {
        vec![ToolDef {
            name: "clock".to_owned(),
            description: "The time.".to_owned(),
            parameters_json: r#"{"type": "object", "properties": {}}"#.to_owned(),
        }]
    }

    async fn call(&self, name: String, arguments_json: String) -> ToolResult {
        self.calls.lock().unwrap().push((name, arguments_json));
        ToolResult {
            content: "It is noon.".to_owned(),
            is_error: false,
        }
    }
}

fn provider(url: String) -> Arc<Provider> {
    Provider::new(Api::Openai, url, None).unwrap()
}

#[tokio::test]
async fn a_chat_streams_its_answer_and_carries_on_from_its_file() {
    let (url, seen) = serve(vec![says("Hello."), says("Again.")]).await;
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("chats/one.jsonl");
    let path = path.to_str().unwrap().to_owned();

    let agent = Agent::new(
        provider(url.clone()),
        "small".to_owned(),
        path.clone(),
        "Be brief.".to_owned(),
        None,
    )
    .unwrap();
    let (events, _rx) = Events::new();
    agent.send("Hi".to_owned(), events.clone()).await.unwrap();

    assert_eq!(events.text(), "Hello.");
    assert!(events.seen.lock().unwrap().contains(&Event::Reply {
        step: 1,
        text: "Hello.".to_owned(),
        reasoning: String::new(),
    }));
    assert!(events.seen.lock().unwrap().contains(&Event::Usage {
        input_tokens: 10,
        cache_read_tokens: 0,
        output_tokens: 2,
    }));

    // A new agent on the same file carries the conversation on, under the
    // model it is given.
    let again = Agent::new(provider(url), "other".to_owned(), path, String::new(), None).unwrap();
    let (events, _rx) = Events::new();
    again.send("More".to_owned(), events.clone()).await.unwrap();
    assert_eq!(events.text(), "Again.");

    let requests = seen.lock().unwrap();
    let (route, second) = &requests[1];
    assert_eq!(route, "/v1/chat/completions");
    assert_eq!(second["model"], "other");
    assert!(second.get("tools").is_none(), "no handler, no tools");
    let said: Vec<&str> = second["messages"]
        .as_array()
        .unwrap()
        .iter()
        .filter_map(|m| m["content"].as_str())
        .collect();
    assert!(said.contains(&"Hi") && said.contains(&"Hello.") && said.contains(&"More"));
}

#[tokio::test]
async fn the_apps_tool_runs_and_the_model_reads_its_result() {
    let (url, seen) = serve(vec![
        stream(&[
            json!({"choices": [{"index": 0, "delta": {"tool_calls": [
                {"index": 0, "id": "c1", "function": {"name": "clock", "arguments": "{\"zone\":\"UTC\"}"}},
                {"index": 1, "id": "c2", "function": {"name": "bash", "arguments": "{}"}}
            ]}}]}),
            json!({"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]}),
        ]),
        says("Noon."),
    ])
    .await;
    let dir = tempfile::tempdir().unwrap();
    let clock = Arc::new(Clock::default());
    let agent = Agent::new(
        provider(url),
        "small".to_owned(),
        dir.path().join("chat.jsonl").to_str().unwrap().to_owned(),
        String::new(),
        Some(clock.clone()),
    )
    .unwrap();
    agent.set_model("tooled".to_owned());
    let (events, _rx) = Events::new();

    agent
        .send("What time is it?".to_owned(), events.clone())
        .await
        .unwrap();

    assert_eq!(
        *clock.calls.lock().unwrap(),
        [("clock".to_owned(), r#"{"zone":"UTC"}"#.to_owned())]
    );
    assert_eq!(events.text(), "Noon.");
    let requests = seen.lock().unwrap();
    let first = &requests[0].1;
    assert_eq!(first["model"], "tooled");
    assert_eq!(first["tools"][0]["function"]["name"], "clock");
    let answers: Vec<&Value> = requests[1].1["messages"]
        .as_array()
        .unwrap()
        .iter()
        .filter(|m| m["role"] == "tool")
        .collect();
    assert_eq!(answers[0]["content"], "It is noon.");
    // A tool the app does not offer is never run; the model is told so.
    assert_eq!(answers[1]["content"], "There is no tool named `bash`.");
}

#[tokio::test]
async fn cancel_interrupts_a_turn_and_the_next_one_runs() {
    let mut writing = says("Half");
    writing.body = format!(
        "data: {}\n\n",
        json!({"choices": [{"index": 0, "delta": {"content": "Half"}}]})
    );
    writing.hang = true;
    let (url, _seen) = serve(vec![writing, says("Whole.")]).await;
    let dir = tempfile::tempdir().unwrap();
    let agent = Agent::new(
        provider(url),
        "small".to_owned(),
        dir.path().join("chat.jsonl").to_str().unwrap().to_owned(),
        String::new(),
        None,
    )
    .unwrap();
    let (events, mut rx) = Events::new();

    let turn = tokio::spawn({
        let agent = Arc::clone(&agent);
        let events = events.clone();
        async move { agent.send("Write a lot".to_owned(), events).await }
    });
    // The model has started writing when the app cancels.
    assert!(matches!(rx.recv().await, Some(Event::Text { .. })));
    assert_eq!(
        agent.send("Too soon".to_owned(), events.clone()).await,
        Err(BitloopError::Busy)
    );
    agent.cancel();
    assert_eq!(turn.await.unwrap(), Err(BitloopError::Interrupted));

    let (events, _rx) = Events::new();
    agent
        .send("Again".to_owned(), events.clone())
        .await
        .unwrap();
    assert_eq!(events.text(), "Whole.");
}

#[tokio::test]
async fn a_tool_whose_parameters_are_not_json_is_refused() {
    struct Broken;
    #[async_trait::async_trait]
    impl ToolHandler for Broken {
        fn list(&self) -> Vec<ToolDef> {
            vec![ToolDef {
                name: "broken".to_owned(),
                description: String::new(),
                parameters_json: "{not json".to_owned(),
            }]
        }
        async fn call(&self, _name: String, _arguments_json: String) -> ToolResult {
            unreachable!()
        }
    }
    let dir = tempfile::tempdir().unwrap();
    let agent = Agent::new(
        provider("http://127.0.0.1:9/v1".to_owned()),
        "small".to_owned(),
        dir.path().join("chat.jsonl").to_str().unwrap().to_owned(),
        String::new(),
        Some(Arc::new(Broken)),
    )
    .unwrap();
    let (events, _rx) = Events::new();
    let sent = agent.send("Hi".to_owned(), events).await;
    assert!(matches!(sent, Err(BitloopError::Invalid { message }) if message.contains("broken")));
}

#[tokio::test]
async fn models_lists_what_the_provider_offers() {
    let (url, seen) = serve(vec![Answer {
        content_type: "application/json",
        body: json!({"data": [{"id": "b"}, {"id": "a"}]}).to_string(),
        hang: false,
    }])
    .await;
    assert_eq!(provider(url).models().await.unwrap(), ["a", "b"]);
    assert_eq!(seen.lock().unwrap()[0].0, "/v1/models");
}
