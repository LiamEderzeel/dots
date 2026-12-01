#!/usr/bin/perl
# Post-process `git log --graph` output:
#  - replace the commit `*` with a circle colored like its branch lane
#  - reduce author names (wrapped in @@...@@) to initials
#  - put ref decorations on their own line, aligned under the hash, as a block
#  - pad the graph to 3 lanes so messages align; wider graphs keep tree indentation
use strict; use warnings; use utf8;
binmode STDIN,  ':utf8';
binmode STDOUT, ':utf8';

my $MIN_GRAPH_WIDTH = 6;
my $hash_col = 0;
my @lines = <STDIN>;

sub cells {
    my ($l) = @_;
    my (@c, $cur);
    $cur = '';
    while ($l =~ /\G(\e\[[0-9;]*m|.)/gcs) {
        my $t = $1;
        if ($t =~ /^\e/) { $cur = ($t eq "\e[m") ? '' : $t; next }
        push @c, [$cur, $t];
    }
    return \@c;
}
my @cells = map { cells($_) } @lines;

for my $i (0 .. $#lines) {
    my $l = $lines[$i];

    if ($l =~ /^(.*?)\@\@D\@\@(.*)$/s) {
        my ($graph, $refs) = ($1, $2);
        (my $text = $refs) =~ s/\e\[[0-9;]*m//g;
        (my $vis = $graph) =~ s/\e\[[0-9;]*m//g;
        my $needs_gap = !($vis =~ m{[\\/_]}) && ($lines[$i + 1] // '') =~ /^(?:\e\[[0-9;]*m|[^*\e])*\*/;
        unless ($text =~ /\S/) {
            print $graph, "\n" if $needs_gap || $vis =~ m{[\\/_]};
            next;
        }
        $refs =~ s/^(?:\e\[[0-9;]*m)*\s+//;
        print $graph, ' ' x ($hash_col - length $vis), "\e[2;37m\x{21B3}\e[m ", $refs;
        print $graph, "\n" if $needs_gap;
        next;
    }

    if ($l =~ /^((?:\e\[[0-9;]*m|[^*\e])*)\*/) {
        my $pre = $1;
        (my $vis = $pre) =~ s/\e\[[0-9;]*m//g;
        my $p = length $vis;

        my $color = '';
        for my $dir (-1, 1) {
            my $j = $i + $dir;
            while ($j >= 0 && $j <= $#lines) {
                my $c = $cells[$j][$p];
                last unless $c && $c->[1] =~ /^[|*]$/;
                if ($c->[1] eq '|' && $c->[0] ne '') { $color = $c->[0]; last }
                $j += $dir;
            }
            last if $color;
        }
        substr($l, length($pre), 1) = $color . "\x{25CF}" . "\e[m";
    }

    if ($l =~ /^((?:\e\[[0-9;]*m|[ |*\\\/_]|\x{25CF})*?)(?=\e\[1;34m[0-9a-f])/) {
        my $graph = $1;
        (my $vis = $graph) =~ s/\e\[[0-9;]*m//g;
        my $pad = $MIN_GRAPH_WIDTH - length $vis;
        substr($l, length $graph, 0) = ' ' x $pad if $pad > 0;
    }

    (my $plain = $l) =~ s/\e\[[0-9;]*m//g;
    $hash_col = length $1 if $plain =~ /^([^0-9a-f]*)[0-9a-f]{7,} \S+ /;

    $l =~ s/@@(.*?)@@/join "", map { uc substr($_,0,1) } split " ", $1/ge;
    print $l;
}
