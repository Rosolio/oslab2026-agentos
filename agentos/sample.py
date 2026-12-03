"""生成用于演示的纯文本 PDF（不依赖第三方库）。"""


def _escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _wrap(text: str, width: int = 88):
    words, lines, current = text.split(), [], ""
    for word in words:
        if current and len(current) + 1 + len(word) > width:
            lines.append(current)
            current = word
        else:
            current = (current + " " + word).strip()
    if current:
        lines.append(current)
    return lines


def make_sample_pdf(path: str, title: str, paragraphs):
    lines = [title, ""]
    for paragraph in paragraphs:
        lines.extend(_wrap(paragraph))
        lines.append("")

    content = ["BT", "/F1 11 Tf", "72 740 Td", "14 TL"]
    content += [f"({_escape(line)}) Tj T*" for line in lines]
    content.append("ET")
    stream = "\n".join(content).encode("latin-1")

    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
    ]

    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for i, obj in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + obj + b"\nendobj\n"

    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode()
    out += b"0000000000 65535 f \n"
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref}\n%%EOF\n"
    ).encode()

    with open(path, "wb") as f:
        f.write(out)
    return path


SAMPLE_DOCS = [
    (
        "Operating Systems Lecture 1: Processes",
        [
            "A process is a program in execution. It owns an address space, a program counter, "
            "registers, and a set of open files. The operating system keeps this information in a "
            "process control block, which is also called the PCB. The PCB stores the process state, "
            "the program counter, scheduling information, memory limits, and accounting data.",
            "A process can be in the running, ready, or blocked state. When the scheduler switches "
            "from one process to another, it performs a context switch. A context switch saves the "
            "registers of the current process and restores the registers of the next process. "
            "Context switches are useful but they also cost time, because no useful user work "
            "happens during the switch.",
            "Processes can create other processes with system calls such as fork and exec. The "
            "parent process may wait for the child to finish. A process that has finished but whose "
            "parent has not collected its exit status is called a zombie process. The operating "
            "system must reclaim the resources of a process when it exits.",
        ],
    ),
    (
        "Operating Systems Lecture 2: CPU Scheduling",
        [
            "The CPU scheduler decides which ready process should run next. A good scheduling policy "
            "should be fair, efficient, and predictable. Common metrics include CPU utilization, "
            "throughput, turnaround time, waiting time, and response time. Different workloads care "
            "about different metrics, so no single policy is best for every system.",
            "First Come First Served is simple and non-preemptive. Short jobs may wait behind a long "
            "job, which is called the convoy effect. Shortest Job First gives the smallest average "
            "waiting time when all jobs arrive together, but it needs to know the burst time in "
            "advance. Shortest Remaining Time First is the preemptive version of this idea.",
            "Round Robin assigns each process a fixed time slice. When the slice ends, the process "
            "goes back to the tail of the ready queue. A small slice gives good response time but "
            "causes many context switches. A large slice reduces overhead but behaves more like "
            "First Come First Served. Priority scheduling can starve low priority tasks, so many "
            "systems use aging to raise the priority of waiting processes over time.",
        ],
    ),
    (
        "Operating Systems Lecture 3: Virtual Memory",
        [
            "Virtual memory gives each process the illusion of a large private address space. The "
            "address space is divided into pages, and physical memory is divided into frames. A page "
            "table maps virtual page numbers to physical frame numbers. Because most programs do not "
            "use all of their pages at once, the operating system can keep only the active pages in "
            "memory and store the rest on disk.",
            "When a process accesses a page that is not in memory, the CPU raises a page fault. The "
            "operating system then chooses a victim frame, writes it back to disk if it is dirty, "
            "loads the requested page, and updates the page table. The translation lookaside buffer, "
            "or TLB, caches recent translations so that most accesses do not require a page table "
            "walk.",
            "Page replacement policies include FIFO, Least Recently Used, and the clock algorithm. "
            "Belady's anomaly shows that FIFO can produce more page faults when the number of frames "
            "increases. Thrashing happens when the system spends most of its time paging instead of "
            "executing useful work. Working set models help the operating system decide how much "
            "memory each process needs.",
        ],
    ),
]
