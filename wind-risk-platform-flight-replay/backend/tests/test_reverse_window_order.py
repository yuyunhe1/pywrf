from types import SimpleNamespace

import pytest

from app.departure_windows import Interval
from app.reverse_window_order import ReverseWindows, WindowOrder
from app.segmented_routing import Forward, LocalKernel


def make_order(graph=None):
    axes = (((0., 1.), (.5,), (0,1)), ((0., 1.), (.5,), (0,1)))
    return WindowOrder((0.,0.), 10., graph, axes)


@pytest.mark.parametrize("algorithm", ["astar", "lpa_star", "wa_lpa_star"])
def test_window_promotes_later_arrival_without_losing_unknown_or_reopening_twice(algorithm):
    kernel = LocalKernel(algorithm)
    order = make_order()
    point = (0.,0.)
    labels = [Forward("gate",point,stamp,cost,0.) for stamp,cost in [(2.,1.),(8.,4.),(12.,2.)]]
    for label in labels:
        kernel.offer(label.stamp,label,label.cost,0.)
    order.replace([("gate",point,Interval(8.,12.,True,False))],kernel)
    chosen, on_time = order.pop(kernel)
    assert chosen is labels[1] and on_time
    assert [kernel.pop(),kernel.pop(),kernel.pop()] == [labels[0],labels[2],None]
    cheaper = Forward("gate",point,8.,.5,0.)
    assert kernel.offer(8.,cheaper,.5,0.)
    assert kernel.pop() is cheaper and kernel.pop() is None


def test_window_update_keeps_exact_open_set_when_priority_sample_is_bounded():
    kernel = LocalKernel("astar")
    order = make_order()
    count = 1800
    for i in range(count):
        label=Forward(i,(0.,0.),float(i),float(i),0.)
        kernel.offer(i,label,label.cost,0.)
    order.replace([("gate",(0.,0.),Interval(100.,1400.))],kernel)
    first,_=order.pop(kernel)
    assert first is not None
    order.replace([],kernel)
    assert order.pop(kernel)==(None,False)
    remaining=[kernel.pop().node for _ in range(count-1)]
    assert set(remaining)|{first.node}==set(range(count))
    assert first.node not in remaining and kernel.pop() is None


def test_reverse_seeds_and_cross_waypoint_legs_cannot_supply_priority():
    interval=Interval(0.,1000.)
    bank=ReverseWindows((0.,0.),(.5,.5),0.,10.)
    root=SimpleNamespace(parent=None,window=interval,node=2,estimate=0.)
    bank.observe(root,(0.,0.))
    assert bank.update() is None
    root.parent=object()
    bank.observe(root,(0.,0.))
    revision,targets=bank.update()
    assert revision==1 and targets[0][2] is interval
    graph=SimpleNamespace(compatible=lambda left,right:left==right,forward_leg=lambda node:node)
    kernel=LocalKernel("wa_lpa_star")
    wrong_leg=Forward(1,(0.,0.),10.,0.,0.)
    kernel.offer(1,wrong_leg,0.,0.)
    order=make_order(graph)
    order.replace(targets,kernel)
    assert order.pop(kernel)==(None,False) and kernel.pop() is wrong_leg


def test_changed_window_and_replaced_label_leave_no_stale_preferred_expansion():
    order=make_order()
    kernel=LocalKernel("lpa_star")
    first=Forward(1,(0.,0.),100.,7.,0.)
    better=Forward(1,(0.,0.),100.,2.,0.)
    kernel.offer(1,first,first.cost,0.)
    order.replace([(1,(0.,0.),Interval(100.,100.))],kernel)
    assert kernel.offer(1,better,better.cost,0.)
    order.offer(1,better,kernel.last_serial)
    order.replace([(1,(0.,0.),Interval(0.,100.,True,False))],kernel)
    assert order.pop(kernel)==(None,False)
    assert kernel.pop() is better and kernel.pop() is None
