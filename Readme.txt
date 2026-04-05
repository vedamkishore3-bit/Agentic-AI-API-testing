Tools:
==============================
Anaconda Python
Sentence transformers
Jupyter Notebook
VSCode - Winddsurf Plugin
Windsurf IDE
Cursor IDE
Eclipse IDE for java
Chrome
git
                +----------------------+
                |     USER INPUT       |
                |----------------------|
                | --test               |
                | --instructions       |
                | --mode              |
                +----------+-----------+
                           |
        +------------------+------------------+
        |                                     |
   SINGLE ENDPOINT MODE                  MODE SELECTOR
   (--test provided)                    (--mode flag)
        |                                     |
        |                         +------------+-------------+
        |                         |                          |
        |                    FULL SUITE MODE           INTENT MODE
        |                  (default / --mode full)   (--mode intent)
        |                         |                          |
        |                         |                          |
        v                         v                          v

+------------------+   +-------------------------+   +---------------------------+
| Build single     |   | Group endpoints         |   | Parse intent              |
| endpoint plan    |   | (api/phones, etc.)      |   | (action, target, update)  |
+------------------+   +-------------------------+   +---------------------------+
        |                         |                          |
        v                         v                          v
+------------------+   +-------------------------+   +---------------------------+
| Run ONLY 1 API   |   | Generate full test plan |   | Build minimal API chain   |
| (few test cases) |   | (CRUD + negative cases) |   | (GET → PUT etc.)          |
+------------------+   +-------------------------+   +---------------------------+
        |                         |                          |
        v                         v                          v
+------------------+   +-------------------------+   +---------------------------+
| Focused testing  |   | Broad API validation    |   | Task execution (goal-based)|
+------------------+   +-------------------------+   +---------------------------+



