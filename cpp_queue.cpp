// DSA Project - C++ std::queue engine
//
// Python sends a WHOLE BATCH of waiting prompts at once.
// Every prompt is pushed into the queue (q.push), then taken
// out from the front one by one (q.front + q.pop), so the
// output order is true FIFO: first in, first out.
//
// Protocol (length-prefixed, so multi-line prompts survive):
//   <count>\n
//   for each job: <id bytes>\n<id>\n<prompt bytes>\n<prompt>\n
// Output uses the exact same format, in queue order.

#include <iostream>
#include <queue>
#include <string>

using namespace std;

struct Job {
    string id;
    string prompt;
};

// Read one length-prefixed field: a number line, then that
// many raw bytes, then one newline.
static bool readField(string &out) {
    string lenLine;
    if (!getline(cin, lenLine)) return false;
    int len = stoi(lenLine);
    out.resize(len);
    if (len > 0) cin.read(&out[0], len);
    cin.get();  // eat the trailing newline
    return true;
}

static void writeField(const string &s) {
    cout << s.size() << "\n" << s << "\n";
}

int main() {
    ios::sync_with_stdio(false);

    string countLine;
    if (!getline(cin, countLine)) return 0;
    int count = stoi(countLine);

    // Step 1: push ALL waiting prompts into the queue
    queue<Job> q;
    for (int i = 0; i < count; i++) {
        Job job;
        if (!readField(job.id)) return 1;
        if (!readField(job.prompt)) return 1;
        q.push(job);
    }

    // Step 2: take prompts out from the front (FIFO order)
    cout << q.size() << "\n";
    while (!q.empty()) {
        Job job = q.front();  // oldest prompt
        q.pop();              // remove it from the queue
        writeField(job.id);
        writeField(job.prompt);
    }

    return 0;
}
