package main

import (
	"bufio"
	"os"
	"sync"
)

// LineWriter: потокобезопасная построчная запись в файл с буфером.
type LineWriter struct {
	mu sync.Mutex
	f  *os.File
	w  *bufio.Writer
}

func NewLineWriter(path string) (*LineWriter, error) {
	f, err := os.OpenFile(path, os.O_CREATE|os.O_WRONLY|os.O_TRUNC, 0o644)
	if err != nil {
		return nil, err
	}
	return &LineWriter{f: f, w: bufio.NewWriterSize(f, 256<<10)}, nil
}

func (l *LineWriter) WriteLine(b []byte) error {
	l.mu.Lock()
	defer l.mu.Unlock()
	if _, err := l.w.Write(b); err != nil {
		return err
	}
	return l.w.WriteByte('\n')
}

// WriteLines пишет пачку строк подряд (строки одного скрейпа не перемешиваются с чужими).
func (l *LineWriter) WriteLines(lines [][]byte) error {
	l.mu.Lock()
	defer l.mu.Unlock()
	for _, b := range lines {
		if _, err := l.w.Write(b); err != nil {
			return err
		}
		if err := l.w.WriteByte('\n'); err != nil {
			return err
		}
	}
	return nil
}

func (l *LineWriter) Flush() error {
	l.mu.Lock()
	defer l.mu.Unlock()
	return l.w.Flush()
}

func (l *LineWriter) Close() error {
	l.mu.Lock()
	defer l.mu.Unlock()
	if err := l.w.Flush(); err != nil {
		l.f.Close()
		return err
	}
	return l.f.Close()
}
